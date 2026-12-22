"""Conservative network boundary for the RASD publisher screenshot pilot."""
from urllib.parse import urlsplit
from .core import publisher_url, safe_url


def approved_publisher_asset(article_url: str, request_url: str) -> bool:
    """Allow only HTTPS resources from the verified publisher and its subdomains.

    This checks names/ports but does not pin DNS answers; host-network egress
    controls are still needed before arbitrary domains can be supported.
    """
    if not publisher_url(article_url) or not safe_url(request_url):
        return False
    try:
        original = urlsplit(article_url).hostname.lower().removeprefix('www.')
        request = urlsplit(request_url)
        host = request.hostname.lower()
        return (request.scheme == 'https'
                and (request.port is None or request.port == 443)
                and (host == original or host.endswith('.' + original)))
    except (ValueError, AttributeError):
        return False
