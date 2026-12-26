import os
from dotenv import load_dotenv
from openai import OpenAI
from utilities.index import (fetch_web_content)
from utilities.menual import system_prompt, user_prompt_prefix
from IPython.display import Markdown, display


load_dotenv(override=True)
api_key = os.getenv("GEMINI_API_KEY")
# gemini_base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"
ollama_base_url = "http://localhost:11434/v1"
model_name = "llama3.2:1b"

if not api_key:
    print("No api key found, make sure .env file contain key with the name 'GEMINI_API_KEY'!")


def message_for(web_content):
    """Create prompt for the LLM."""
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt_prefix + web_content}
    ]

def summerize(url):
    """"""
    gemini = OpenAI(base_url=ollama_base_url, api_key="ollama")
    content = fetch_web_content(url=url)

    response = gemini.chat.completions.create(
        model=model_name,
        messages=message_for(content)
    )

    return response.choices[0].message.content

def main():
    summary = summerize("https://roadmap.sh")
    print(Markdown(display(summary)))

if __name__ == "__main__":
    main()
