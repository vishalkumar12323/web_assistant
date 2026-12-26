from bs4 import BeautifulSoup
import requests


# Standard headers to fetch a website
headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.0.0 Safari/537.36"
}


def fetch_web_content(url):
    """Return the title and the contents of the website at the given url;
    truncate to 2,000."""
    response = requests.get(url=url, headers=headers)
    soup = BeautifulSoup(response.content, "html.parser")

    title = soup.title.string if soup.title else "No title found!"
    if soup.body:
        for irrelevant in soup.body(["script", "style", "img", "input"]):
            irrelevant.decompose()
        text = soup.body.get_text(separator="\n", strip=True)
    else:
        text = ""
    return (title + "\n\n" + text)

def fetch_web_links(url):
    """Returns all the links found in website at the given url."""
    response = requests.get(url, headers)
    soup = BeautifulSoup(response.content, "html.parser")
    links = []
    for link in soup.find_all('a'):
        links.append(link.get('href'))

    return [link for link in links if link]