import requests
import time
import json
import os
from dotenv import load_dotenv


load_dotenv()

API_KEY = os.getenv("RIOT_API_KEY")
HEADERS = {"X-Riot-Token": API_KEY}

print(API_KEY)

REGION = "euw1"
REGIONAL_ROUTING = "europe"

SLEEP_TIME = 1.5 #since riot's api is limited if not in production to20 per second and 100 every 2 mins
                 # 1st lim = 1/20 = 0.05 sec
                 # 2nd lim = 120/100 = 1.2 sec . with 1.5 both limites are respected
                 
#gets the master league for given queue
def get_players_master():
    url = f"https://{REGION}.api.riotgames.com/lol/league/v4/masterleagues/by-queue/RANKED_SOLO_5x5"
    request = requests.get(url,headers=HEADERS)
    
    if request.status_code!=200:
        raise Exception(request.status_code)
    
    return request.json()["entries"]

#gets the last 20 games of a master player by puuid
def get_matches(puuid):
    url = f"https://{REGIONAL_ROUTING}.api.riotgames.com/lol/match/v5/matches/by-puuid/{puuid}/ids?count=20"
    request = requests.get(url, headers=HEADERS)
    return request.json()

#if the file where data is stored exists, it opens it and stores it in a set. If, it creates the set
def load_existing():
    if not os.path.exists("matches.txt"):
        return set()
    with open("matches.txt", "r") as f:
        return set(f.read().splitlines())

#saves the information of the game in the file
def save_match(match_id):
    with open("matches.txt", "a") as f:
        f.write(match_id + "\n")

# main thread to collect the data
def main():
    time.sleep(SLEEP_TIME) # to make the call every x seconds
    
    #gets the set
    existing = load_existing()
    
    #gets the players
    players = get_players_master() #gets the list of players in master
    
    #for every player gets the puuid and then the matches of that said summoner and adds it to the set
    for player in players:
        try:
            puuid = player["puuid"]
            matches = get_matches(puuid)
            
            for m in matches:
                if m not in existing:
                    save_match(m)
                    existing.add(m)
        
        except Exception as err:
            print("Error ocurred: ", err)

if __name__ == "__main__":
    main()