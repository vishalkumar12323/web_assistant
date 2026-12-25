import os
from dotenv import load_dotenv

load_dotenv(override=True)
api_key = os.getenv("GEMINI_API_KEY")

if not api_key:
    print("No api key found, make sure .env file contain key with the name 'GEMINI_API_KEY'!")


