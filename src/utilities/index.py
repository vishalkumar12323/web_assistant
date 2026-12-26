from IPython.display import Markdown, display



def message_for(website):
    """Create prompt for the LLM."""
    return [
        {"role": "system", "content": "system_promt"},
        {"role": "user", "content": "message"}
    ]

def summerize(url):
    """Fetch and summerize a website using LLM"""
    