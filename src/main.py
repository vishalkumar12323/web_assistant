import os
from dotenv import load_dotenv
from google import genai

load_dotenv(override=True)
api_key = os.getenv("GEMINI_API_KEY")

if not api_key:
    print("No api key found, make sure .env file contain key with the name 'GEMINI_API_KEY'!")


def get_model_ans():
    ai = genai.Client(api_key=api_key)
    interaction = ai.interactions.create(
        model="gemini-helium",
        input="Hello gemini-helium, this is my first ever chat with you! Hi, my name is vishal and I want to know what's your capabilities, what can you do? what connot?"
    )
    return interaction.output_text

def main():
    print(get_model_ans())

if __name__ == "__main__":
    main()