import json
import logging
import os
from dotenv import load_dotenv
from utilities.scraper import scrape_website

load_dotenv(override=True)
api_key = os.getenv("GEMINI_API_KEY")

if not api_key:
    print("No api key found, make sure .env file contain key with the name 'GEMINI_API_KEY'!")


def main():
    # logging.basicConfig(level=logging.DEBUG)
    page = scrape_website("https://roadmap.sh")
    print(json.dumps(page.to_dict(), indent=2))

if __name__ == "__main__":
    main()
