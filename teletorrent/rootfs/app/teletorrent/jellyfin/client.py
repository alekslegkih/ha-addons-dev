import requests

from teletorrent.core.logger import get_logger

logger = get_logger(__name__)


# ------------------------------------------------------------------------------
# Internal state
# ------------------------------------------------------------------------------

_session = None
_url = None
_api_key = None


# ------------------------------------------------------------------------------
# Инициализация
# ------------------------------------------------------------------------------

def init(config):
    # Инициализация клиента Jellyfin.

    global _session, _url, _api_key

    jcfg = config.get("jellyfin", {})

    _url = jcfg.get("url")
    _api_key = jcfg.get("api_key")

    _session = requests.Session()

    if not _url or not _api_key:
        logger.yellow("Jellyfin is not configured")
        return

    logger.log(f"Jellyfin client initialized: {_url}")


# ------------------------------------------------------------------------------
# Внутренний запрос
# ------------------------------------------------------------------------------

def _api_get(endpoint, timeout=10):
    # Выполняет GET-запрос к Jellyfin API.

    if not _session or not _url or not _api_key:
        raise RuntimeError("Jellyfin is not configured")

    url = f"{_url.rstrip('/')}/{endpoint.lstrip('/')}"

    headers = {
        "Authorization": f'MediaBrowser Token="{_api_key}"',
        "Accept": "application/json"
    }

    response = _session.get(
        url,
        headers=headers,
        timeout=timeout
    )

    response.raise_for_status()

    return response.json()


# ------------------------------------------------------------------------------
# Публичный API: список медиатек
# ------------------------------------------------------------------------------

def list_libraries():
    # Получает список медиатек Jellyfin.

    data = _api_get("/Library/VirtualFolders")

    if not isinstance(data, list):
        raise RuntimeError("Unexpected Jellyfin response: expected a list")

    libraries = []

    for item in data:
        libraries.append({
            "name": item.get("Name"),
            "collection_type": item.get("CollectionType"),
            "locations": item.get("Locations", []),
            "item_id": item.get("ItemId")
        })

    logger.log(f"Jellyfin libraries received: {len(libraries)}")

    return libraries
