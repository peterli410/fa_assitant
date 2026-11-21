import asyncio
from contextlib import suppress
from ipaddress import IPv4Address, ip_address
from urllib.parse import urlsplit

from async_upnp_client.aiohttp import AiohttpRequester
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.search import async_search
from didl_lite import didl_lite


AV_TRANSPORT = "urn:schemas-upnp-org:service:AVTransport:"


def media_metadata(media: dict) -> str:
    media_class = didl_lite.Photo if media["media_type"] == "image" else didl_lite.VideoItem
    resource = didl_lite.Resource(uri=media["url"], protocol_info=f"http-get:*:{media['mime_type']}:*",
                                  size=str(media["size"]))
    item = media_class(id=media["id"], parent_id="0", title=media["name"],
                       restricted="1", resources=[resource])
    return didl_lite.to_xml_string(item).decode("utf-8")


class DlnaController:
    def __init__(self, source_ip: str = "0.0.0.0"):
        IPv4Address(source_ip)
        self.source_ip = source_ip
        self._factory = UpnpFactory(AiohttpRequester(timeout=10), non_strict=True)
        self._devices = {}
        self._sessions = {}
        self._slideshows = {}
        self._lock = asyncio.Lock()

    async def discover(self, timeout: int = 4) -> dict:
        if not 1 <= timeout <= 15:
            raise ValueError("Discovery timeout must be 1-15 seconds.")
        locations = set()

        async def found(headers):
            location = headers.get("location", "")
            try:
                parsed = urlsplit(location)
                address = ip_address(parsed.hostname or "")
                if (parsed.scheme in {"http", "https"} and not parsed.username and not parsed.password
                        and (address.is_private or address.is_link_local)
                        and not address.is_loopback and not address.is_unspecified and not address.is_multicast
                        and len(locations) < 64):
                    locations.add(location)
            except ValueError:
                return

        await async_search(found, timeout=timeout, search_target=AV_TRANSPORT + "1",
                           source=(self.source_ip, 0))
        semaphore = asyncio.Semaphore(8)

        async def load(location):
            async with semaphore:
                try:
                    device = await asyncio.wait_for(self._factory.async_create_device(location), timeout=20)
                    for candidate in device.all_devices:
                        transports = [service for service in candidate.services.values()
                                      if service.service_type.startswith(AV_TRANSPORT)]
                        if transports and transports[0].has_action("SetAVTransportURI") and transports[0].has_action("Play"):
                            return candidate, transports[0], location, None
                    return None, None, location, "No controllable AVTransport service."
                except Exception as error:
                    return None, None, location, str(error)

        results = await asyncio.gather(*(load(location) for location in sorted(locations)))
        items, errors = [], []
        async with self._lock:
            for device, transport, location, error in results:
                if error:
                    errors.append({"location": location, "error": error})
                    continue
                self._devices[device.udn] = (device, transport)
                items.append({"tv_id": device.udn, "name": device.friendly_name,
                              "model": device.model_name, "location": location,
                              "actions": sorted(transport.actions)})
        return {"items": items, "errors": errors}

    def _transport(self, tv_id: str):
        if tv_id not in self._devices:
            raise ValueError("Unknown TV ID. Discover TVs first and select a returned tv_id.")
        return self._devices[tv_id][1]

    async def _call(self, tv_id: str, action: str, **arguments):
        transport = self._transport(tv_id)
        if not transport.has_action(action):
            raise ValueError(f"This TV does not support {action}.")
        return dict(await transport.action(action).async_call(InstanceID=0, **arguments))

    async def _show(self, tv_id: str, media: dict):
        await self._call(tv_id, "SetAVTransportURI", CurrentURI=media["url"],
                         CurrentURIMetaData=media_metadata(media))
        await self._call(tv_id, "Play", Speed="1")

    async def _cancel_slideshow(self, tv_id: str):
        task = self._slideshows.pop(tv_id, None)
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def cast(self, tv_id: str, media: list[dict], slide_seconds: int | None = None) -> dict:
        if not 1 <= len(media) <= 200:
            raise ValueError("Select 1-200 indexed media items.")
        if slide_seconds is not None:
            if not 2 <= slide_seconds <= 3600 or any(item["media_type"] != "image" for item in media):
                raise ValueError("Slideshows require images only and an interval of 2-3600 seconds.")
        async with self._lock:
            self._transport(tv_id)
            await self._cancel_slideshow(tv_id)
            try:
                await self._show(tv_id, media[0])
            except Exception:
                self._sessions.pop(tv_id, None)
                raise
            self._sessions[tv_id] = {"items": media, "position": 0, "state": "playing", "error": None}
            if slide_seconds is not None and len(media) > 1:
                self._slideshows[tv_id] = asyncio.create_task(self._advance_slides(tv_id, slide_seconds))
            return self._status(tv_id)

    async def _advance_slides(self, tv_id: str, seconds: int):
        try:
            while True:
                await asyncio.sleep(seconds)
                async with self._lock:
                    session = self._sessions[tv_id]
                    next_position = session["position"] + 1
                    if next_position >= len(session["items"]):
                        session["state"] = "slideshow_finished"
                        return
                    await self._show(tv_id, session["items"][next_position])
                    session["position"] = next_position
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._sessions[tv_id]["error"] = str(error)
            self._sessions[tv_id]["state"] = "error"

    def _status(self, tv_id: str) -> dict:
        session = self._sessions.get(tv_id)
        if session is None:
            return {"tv_id": tv_id, "state": "no_session"}
        return {"tv_id": tv_id, "state": session["state"], "error": session["error"],
                "position": session["position"] + 1, "count": len(session["items"]),
                "current": session["items"][session["position"]],
                "delivery": "TV fetches the NAS URL directly. Commands accepted; rendering is not verified."}

    async def control(self, tv_id: str, command: str) -> dict:
        if command not in {"next", "previous", "pause", "play", "stop", "status"}:
            raise ValueError("Command must be next, previous, pause, play, stop or status.")
        async with self._lock:
            self._transport(tv_id)
            if command == "status":
                result = self._status(tv_id)
                result["transport"] = await self._call(tv_id, "GetTransportInfo")
                return result
            if command in {"next", "previous"}:
                session = self._sessions.get(tv_id)
                if session is None:
                    raise ValueError("No active cast queue.")
                position = session["position"] + (1 if command == "next" else -1)
                if not 0 <= position < len(session["items"]):
                    raise ValueError("Already at the beginning or end of the queue.")
                await self._cancel_slideshow(tv_id)
                await self._show(tv_id, session["items"][position])
                session.update(position=position, state="playing", error=None)
            else:
                await self._cancel_slideshow(tv_id)
                await self._call(tv_id, {"pause": "Pause", "play": "Play", "stop": "Stop"}[command],
                                 **({"Speed": "1"} if command == "play" else {}))
                if tv_id in self._sessions:
                    self._sessions[tv_id]["state"] = {"pause": "paused", "play": "playing", "stop": "stopped"}[command]
            return self._status(tv_id)

    async def close(self):
        for tv_id in list(self._slideshows):
            await self._cancel_slideshow(tv_id)