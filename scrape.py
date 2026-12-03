import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from urllib.parse import urlparse

def scrape_page(url):
    
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"

    parsed_url = urlparse(url)
    if not parsed_url.netloc:
        raise ValueError(f"Invalid website URL: {url!r}")

    retry_strategy = Retry(
        total=3,
        connect=3,
        read=3,
        backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        respect_retry_after_header=True,
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry_strategy))
    session.mount("http://", HTTPAdapter(max_retries=retry_strategy))

    try:
        response = session.get(
            url,
            params={},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=(5, 15),
        )
    except requests.exceptions.RequestException as error:
        raise RuntimeError(f"Could not connect to {url}: {error}") from error

    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    for element in soup(["script", "style", "nav", "footer", "header"]):
        element.decompose()

    text = soup.get_text(separator="\n")


    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    
    return "\n".join(lines)