import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree

from aiohttp import web

from dlna_controller import DlnaController, media_metadata


def sample_media(media_type="image"):
    return {"id": "photo-id", "name": "Family & friends.jpg", "media_type": media_type,
            "mime_type": "image/jpeg" if media_type == "image" else "video/mp4", "size": 42,
            "url": "http://192.168.1.20/photos/Family%20%26%20friends.jpg"}


class DlnaControllerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.controller = DlnaController()
        self.addAsyncCleanup(self.controller.close)
        self.actions = {name: SimpleNamespace(async_call=AsyncMock(return_value={})) for name in
                        ("SetAVTransportURI", "Play", "Pause", "Stop", "GetTransportInfo")}
        self.service = SimpleNamespace(has_action=lambda name: name in self.actions,
                                       action=lambda name: self.actions[name])
        self.controller._devices["tv-id"] = (None, self.service)

    async def test_cast_uses_direct_nas_uri_and_didl(self):
        media = sample_media()
        metadata = ElementTree.fromstring(media_metadata(media))
        self.assertEqual(metadata.find(".//{*}title").text, media["name"])
        self.assertEqual(metadata.find(".//{*}res").text, media["url"])
        result = await self.controller.cast("tv-id", [media])
        self.actions["SetAVTransportURI"].async_call.assert_awaited_once_with(
            InstanceID=0, CurrentURI=media["url"], CurrentURIMetaData=media_metadata(media))
        self.actions["Play"].async_call.assert_awaited_once_with(InstanceID=0, Speed="1")
        self.assertEqual(result["position"], 1)

    async def test_queue_controls_and_stop_cancel_slideshow(self):
        await self.controller.cast("tv-id", [sample_media(), sample_media()], slide_seconds=10)
        self.assertFalse(self.controller._slideshows["tv-id"].done())
        result = await self.controller.control("tv-id", "next")
        self.assertEqual(result["position"], 2)
        self.assertNotIn("tv-id", self.controller._slideshows)
        with self.assertRaises(ValueError):
            await self.controller.control("tv-id", "next")
        self.assertEqual((await self.controller.control("tv-id", "previous"))["position"], 1)
        self.assertEqual((await self.controller.control("tv-id", "pause"))["state"], "paused")
        self.assertEqual((await self.controller.control("tv-id", "stop"))["state"], "stopped")

    async def test_transport_failure_is_not_reported_as_success(self):
        self.actions["SetAVTransportURI"].async_call.side_effect = OSError("TV offline")
        with self.assertRaises(OSError):
            await self.controller.cast("tv-id", [sample_media()])
        self.actions["Play"].async_call.assert_not_awaited()
        self.assertEqual(self.controller._status("tv-id")["state"], "no_session")

    async def test_invalid_casts(self):
        for tv_id, items, interval in (("unknown", [sample_media()], None), ("tv-id", [], None),
                                       ("tv-id", [sample_media("video")], 5)):
            with self.assertRaises(ValueError):
                await self.controller.cast(tv_id, items, interval)

    async def test_slideshow_advances_and_finishes_without_media_fetch(self):
        with patch("dlna_controller.asyncio.sleep", new_callable=AsyncMock):
            await self.controller.cast("tv-id", [sample_media(), sample_media()], slide_seconds=2)
            await self.controller._slideshows["tv-id"]
        self.assertEqual(self.controller._status("tv-id")["state"], "slideshow_finished")
        self.assertEqual(self.controller._status("tv-id")["position"], 2)
        self.assertEqual(self.actions["Play"].async_call.await_count, 2)

    async def test_slideshow_failure_is_visible(self):
        self.actions["Play"].async_call.side_effect = [{}, OSError("TV disconnected")]
        with patch("dlna_controller.asyncio.sleep", new_callable=AsyncMock):
            await self.controller.cast("tv-id", [sample_media(), sample_media()], slide_seconds=2)
            await self.controller._slideshows["tv-id"]
        result = self.controller._status("tv-id")
        self.assertEqual(result["state"], "error")
        self.assertIn("TV disconnected", result["error"])

    async def test_real_upnp_xml_and_soap_only_contact_renderer(self):
        requests = []
        device_xml = """<root xmlns="urn:schemas-upnp-org:device-1-0">
          <specVersion><major>1</major><minor>0</minor></specVersion><device>
          <deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
          <friendlyName>Test TV</friendlyName><manufacturer>Test</manufacturer>
          <modelName>Renderer</modelName><UDN>uuid:soap-tv</UDN><serviceList><service>
          <serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType>
          <serviceId>urn:upnp-org:serviceId:AVTransport</serviceId>
          <SCPDURL>/transport.xml</SCPDURL><controlURL>/control</controlURL>
          <eventSubURL>/events</eventSubURL></service></serviceList></device></root>"""
        namespace = "urn:schemas-upnp-org:service-1-0"
        service_xml = ElementTree.Element("scpd", xmlns=namespace)
        action_list = ElementTree.SubElement(service_xml, "actionList")
        fields = {"InstanceID": "ui4", "CurrentURI": "string", "CurrentURIMetaData": "string", "Speed": "string"}
        for action_name, arguments in (("SetAVTransportURI", ["InstanceID", "CurrentURI", "CurrentURIMetaData"]),
                                       ("Play", ["InstanceID", "Speed"])):
            action = ElementTree.SubElement(action_list, "action")
            ElementTree.SubElement(action, "name").text = action_name
            argument_list = ElementTree.SubElement(action, "argumentList")
            for argument_name in arguments:
                argument = ElementTree.SubElement(argument_list, "argument")
                for key, value in (("name", argument_name), ("direction", "in"), ("relatedStateVariable", argument_name)):
                    ElementTree.SubElement(argument, key).text = value
        variables = ElementTree.SubElement(service_xml, "serviceStateTable")
        for name, field_type in fields.items():
            variable = ElementTree.SubElement(variables, "stateVariable", sendEvents="no")
            ElementTree.SubElement(variable, "name").text = name
            ElementTree.SubElement(variable, "dataType").text = field_type

        async def handle(request):
            body = await request.text()
            requests.append((request.method, request.path, body))
            if request.path == "/device.xml":
                response = device_xml
            elif request.path == "/transport.xml":
                response = ElementTree.tostring(service_xml, encoding="unicode")
            elif request.path == "/control":
                action_name = request.headers["SOAPAction"].strip('"').split("#")[1]
                response = ('<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                            f'<u:{action_name}Response xmlns:u="urn:schemas-upnp-org:service:AVTransport:1"/>'
                            '</s:Body></s:Envelope>')
            else:
                self.fail("Controller must not request media bytes")
            return web.Response(text=response, content_type="text/xml")

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        device = await self.controller._factory.async_create_device(f"http://127.0.0.1:{port}/device.xml")
        transport = device.services["urn:schemas-upnp-org:service:AVTransport:1"]
        self.controller._devices[device.udn] = (device, transport)
        await self.controller.cast(device.udn, [sample_media()])
        self.assertEqual([(method, path) for method, path, _ in requests],
                         [("GET", "/device.xml"), ("GET", "/transport.xml"), ("POST", "/control"), ("POST", "/control")])
        soap = ElementTree.fromstring(requests[2][2])
        self.assertEqual(soap.find(".//CurrentURI").text, sample_media()["url"])

    async def test_discovery_deduplicates_and_filters_invalid_locations(self):
        self.service.service_type = "urn:schemas-upnp-org:service:AVTransport:1"
        self.service.actions = self.actions
        device = SimpleNamespace(udn="found-tv", friendly_name="Living room", model_name="Test TV",
                                 services={"transport": self.service})
        device.all_devices = [device]

        async def search(callback, **kwargs):
            for location in ("http://192.168.1.30/device.xml", "http://192.168.1.30/device.xml",
                             "http://127.0.0.1/admin", "http://8.8.8.8/public"):
                await callback({"location": location})

        with patch("dlna_controller.async_search", side_effect=search), \
                patch.object(self.controller._factory, "async_create_device", AsyncMock(return_value=device)) as factory:
            result = await self.controller.discover()
        factory.assert_awaited_once_with("http://192.168.1.30/device.xml")
        self.assertEqual(result["items"][0]["tv_id"], "found-tv")
        self.assertIn("found-tv", self.controller._devices)


if __name__ == "__main__":
    unittest.main()