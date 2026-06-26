import requests
import time
import json
import os
from dotenv import load_dotenv

os.makedirs("raw_matches",exist_ok=True)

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
def get_match_info(matchId):
    url = f"https://{REGIONAL_ROUTING}.api.riotgames.com/lol/match/v5/matches/{matchId}"
    request = requests.get(url,headers=HEADERS)
    
    if request.status_code!=200:
        raise Exception(request.status_code)
    
    return request.json()

#saves the information of the game in the file
def save_match(match_id,data):
    with open(f"raw_matches/{match_id}.json", "w") as f:
        json.dump(data,f)

# main thread to collect the data
def main():
    time.sleep(SLEEP_TIME) # to make the call every x seconds
    
    #opens matches.txt to obtain every match JSON
    with open("matches.txt","r") as f:
        matches = f.read().splitlines()
    
    for match_id in matches:
        data = get_match_info(match_id)
        save_match(match_id,data)
        

if __name__ == "__main__":
    main()