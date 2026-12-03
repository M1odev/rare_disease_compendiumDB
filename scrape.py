import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from urllib.parse import urlparse
from requests.exceptions import RequestException

def scrape_page(url):
    
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"

    parsed_url = urlparse(url)
    if not parsed_url.netloc:
        raise ValueError(f"Invalid website URL: {url!r}")

    retry_strategy = Retry(
        total=4,
        connect=4,
        read=4,
        other=4,
        backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        respect_retry_after_header=True,
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry_strategy))
    session.mount("http://", HTTPAdapter(max_retries=retry_strategy))

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/58.0.3029.110 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        response = session.get(url, headers=headers, timeout=(10, 30))
    except RequestException as error:
        # Some sites intermittently reset pooled TLS connections. A fresh
        # request avoids reusing that connection before reporting the failure.
        try:
            response = requests.get(url, headers=headers, timeout=(10, 30))
        except RequestException as retry_error:
            raise RuntimeError(f"Could not connect to {url}: {retry_error}") from retry_error

    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    for element in soup(["script", "style", "nav", "footer", "header"]):
        element.decompose()

    text = soup.get_text(separator="\n")


    lines = [line.strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    
    return "\n".join(lines)