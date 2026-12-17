"""HTTP client for the monitor's automatically paired local API."""
from aiohttp import ClientError, ClientTimeout
from yarl import URL


class CannotConnect(Exception):
    """The monitor could not be reached."""


class AlreadyPaired(Exception):
    """Another Home Assistant instance owns this monitor."""


def base_url(host, port):
    """Format IPv4 and IPv6 addresses safely."""
    return str(URL.build(scheme="http", host=host, port=port))


async def async_pair(session, host, port, device_id, key):
    """Verify the discovered identity and perform an idempotent pairing."""
    url = base_url(host, port)
    try:
        async with session.get(url + "/info", timeout=ClientTimeout(total=5), allow_redirects=False) as response:
            response.raise_for_status()
            info = await response.json()
        if not isinstance(info, dict) or info.get("id") != device_id or info.get("protocol") != 1:
            raise CannotConnect("Discovery identity changed")
        async with session.post(
            url + "/pair", json={"id": device_id, "key": key},
            timeout=ClientTimeout(total=5), allow_redirects=False,
        ) as response:
            if response.status == 409:
                raise AlreadyPaired()
            response.raise_for_status()
            result = await response.json()
        if not isinstance(result, dict) or result.get("id") != device_id or result.get("paired") is not True:
            raise CannotConnect("Pairing was not confirmed")
    except (ClientError, TimeoutError, ValueError) as err:
        raise CannotConnect() from err
