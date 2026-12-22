"""The printer's own Bluetooth: BlueZ (bluetoothd) on the system D-Bus,
through dbus-fast, in an asyncio loop of its own (one thread). Only
bluetooth_scale.py imports it, and only for a Bluetooth scale, so printers
without dbus-fast never load it.

ScaleDriver finds the scale (Adapter1 discovery, LE only), connects
(Device1.Connect), waits for its services, starts notifications on every
characteristic that notifies or indicates (GattCharacteristic1.StartNotify,
the values come as PropertiesChanged "Value") and writes Renpho's tare
(WriteValue, with a response). It feeds a ScaleTracker
(bluetooth_scale.py). A scale BlueZ still holds connected (Klipper
restarted) is taken as it is; the driver disconnects when it stops."""

import asyncio
import logging

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from . import scale_frames

LOGGER = logging.getLogger(__name__)

BLUEZ = "org.bluez"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
PROPERTIES = "org.freedesktop.DBus.Properties"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
GATT_SERVICE = "org.bluez.GattService1"
GATT_CHARACTERISTIC = "org.bluez.GattCharacteristic1"


class Unavailable(Exception):
    """No BlueZ to work with: the scale stays unavailable, tried again
    later."""


class LinkError(Exception):
    """One try at the scale failed."""


class BluezError(Exception):
    def __init__(self, name, text):
        Exception.__init__(self, "%s: %s" % (name, text) if text else name)
        self.name = name
        self.text = text


def plain(value):
    """D-Bus values without their Variant wrappers."""
    if isinstance(value, Variant):
        return plain(value.value)
    if isinstance(value, dict):
        return dict((k, plain(v)) for k, v in value.items())
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def device_path(adapter_path, address):
    return "%s/dev_%s" % (adapter_path, address.upper().replace(":", "_"))


def _uuid_short(uuid):
    return scale_frames.short_uuid(uuid)


class Bluez(object):
    """One system-bus connection to BlueZ: the adapter in use, the devices
    it reports while searching, and the signals the links wait on."""

    def __init__(self, bus):
        self.bus = bus
        self.adapter = None
        self.devices = {}        # device path -> its Device1 properties
        self.links = {}          # device path -> Link
        self.on_advert = None    # (address, name, rssi, uuids, companies) while searching

    @classmethod
    async def open(cls, adapter=None, bus_address=None):
        try:
            if bus_address:
                bus = await MessageBus(bus_address=bus_address).connect()
            else:
                bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        except Exception as exc:
            raise Unavailable("no D-Bus system bus (%s)" % exc)
        self = cls(bus)
        try:
            await self.call("/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s",
                            ["type='signal',sender='%s'" % BLUEZ], destination="org.freedesktop.DBus")
            bus.add_message_handler(self._on_message)
            objects = await self.objects()
            self.adapter = self._pick_adapter(objects, adapter)
        except Exception:
            self.close()
            raise
        return self

    def close(self):
        try:
            self.bus.disconnect()
        except Exception:
            pass

    @property
    def adapter_name(self):
        return (self.adapter or "").rsplit("/", 1)[-1]

    async def call(self, path, interface, member, signature="", body=(), destination=BLUEZ,
                   timeout=10.):
        message = Message(destination=destination, path=path, interface=interface, member=member,
                          signature=signature, body=list(body))
        reply = await asyncio.wait_for(self.bus.call(message), timeout)
        if reply.message_type == MessageType.ERROR:
            text = str(reply.body[0]) if reply.body else ""
            if reply.error_name in ("org.freedesktop.DBus.Error.ServiceUnknown",
                                    "org.freedesktop.DBus.Error.NameHasNoOwner"):
                raise Unavailable("BlueZ (bluetoothd) is not running")
            raise BluezError(reply.error_name, text)
        return reply.body

    async def objects(self):
        body = await self.call("/", OBJECT_MANAGER, "GetManagedObjects")
        return plain(body[0])

    async def get_all(self, path, interface):
        body = await self.call(path, PROPERTIES, "GetAll", "s", [interface])
        return plain(body[0])

    async def get(self, path, interface, name):
        body = await self.call(path, PROPERTIES, "Get", "ss", [interface, name])
        return plain(body[0])

    @staticmethod
    def _pick_adapter(objects, wanted):
        found = sorted((path, ifaces[ADAPTER]) for path, ifaces in objects.items() if ADAPTER in ifaces)
        if not found:
            raise Unavailable("BlueZ sees no Bluetooth adapter")
        if wanted:
            want = wanted.lower()
            found = [(p, a) for p, a in found
                     if p.rsplit("/", 1)[-1] == want or str(a.get("Address", "")).lower() == want]
            if not found:
                raise Unavailable("no Bluetooth adapter %s" % wanted)
        powered = [p for p, a in found if a.get("Powered")]
        if not powered:
            raise Unavailable("Bluetooth is off (%s is not powered)" % found[0][0].rsplit("/", 1)[-1])
        return powered[0]

    # Searching -------------------------------------------------------------

    async def start_discovery(self):
        try:
            await self.call(self.adapter, ADAPTER, "SetDiscoveryFilter", "a{sv}",
                            [{"Transport": Variant("s", "le")}])
        except BluezError as exc:
            LOGGER.debug("lanetag_klipper: Bluetooth discovery filter: %s", exc)
        try:
            await self.call(self.adapter, ADAPTER, "StartDiscovery")
        except BluezError as exc:
            if exc.name != "org.bluez.Error.InProgress":
                raise LinkError("could not search for the scale: %s" % exc)

    async def stop_discovery(self):
        try:
            await self.call(self.adapter, ADAPTER, "StopDiscovery")
        except (BluezError, asyncio.TimeoutError):
            pass        # not searching (another program's discovery, or BlueZ gone)

    async def forget(self, match):
        """Drops BlueZ's cached copies of the scale searched for (not
        connected, paired, bonded or trusted), so hearing it again is an
        InterfacesAdded, whatever RSSI the controller reports. match:
        (address, name, rssi, uuids, companies) -> bool."""
        prefix = self.adapter + "/"
        for path, ifaces in (await self.objects()).items():
            props = ifaces.get(DEVICE)
            if not props or not path.startswith(prefix):
                continue
            if any(props.get(k) for k in ("Connected", "Paired", "Bonded", "Trusted")):
                continue
            if not match(*self._advert(props)):
                continue
            try:
                await self.call(self.adapter, ADAPTER, "RemoveDevice", "o", [path])
            except BluezError as exc:
                LOGGER.debug("lanetag_klipper: Bluetooth: could not drop %s: %s", path, exc)
            self.devices.pop(path, None)

    async def seen(self):
        """The devices BlueZ is hearing right now (an RSSI: seen in the
        current discovery), as adverts."""
        objects = await self.objects()
        prefix = self.adapter + "/"
        for path, ifaces in objects.items():
            if path.startswith(prefix) and DEVICE in ifaces:
                self.devices[path] = dict(ifaces[DEVICE])
        return [self._advert(props) for path, props in self.devices.items()
                if path.startswith(prefix) and props.get("RSSI") is not None]

    @staticmethod
    def _advert(props):
        return (str(props.get("Address", "")), str(props.get("Name") or ""), props.get("RSSI"),
                list(props.get("UUIDs") or ()), list((props.get("ManufacturerData") or {}).keys()))

    def _heard(self, path, props):
        """A device BlueZ reported (InterfacesAdded, or its advertised
        properties changed) while searching: heard now, with or without an
        RSSI (a controller may report none: 127, which BlueZ leaves out)."""
        if self.on_advert is not None and self.adapter and path.startswith(self.adapter + "/"):
            self.on_advert(*self._advert(props))

    # Signals ---------------------------------------------------------------

    def _on_message(self, message):
        if message.message_type != MessageType.SIGNAL:
            return None
        try:
            if message.member == "InterfacesAdded" and message.interface == OBJECT_MANAGER:
                path, ifaces = message.body[0], plain(message.body[1])
                if DEVICE in ifaces:
                    self.devices[path] = dict(ifaces[DEVICE])
                    self._heard(path, self.devices[path])
            elif message.member == "InterfacesRemoved" and message.interface == OBJECT_MANAGER:
                path, names = message.body[0], message.body[1]
                if DEVICE in names:
                    self.devices.pop(path, None)
                    link = self.links.get(path)
                    if link is not None:
                        link.closed.set()
            elif message.member == "PropertiesChanged" and message.interface == PROPERTIES:
                interface, changed = message.body[0], plain(message.body[1])
                path = message.path
                if interface == DEVICE:
                    props = self.devices.setdefault(path, {})
                    props.update(changed)
                    link = self.links.get(path)
                    if link is not None and changed.get("Connected") is False:
                        link.closed.set()
                    if any(k in changed for k in ("RSSI", "Name", "ManufacturerData", "ServiceData", "UUIDs")):
                        self._heard(path, props)
                elif interface == GATT_CHARACTERISTIC and "Value" in changed:
                    device = path.split("/service", 1)[0]
                    link = self.links.get(device)
                    if link is not None:
                        link.value(path, bytes(bytearray(changed["Value"])))
        except Exception:
            LOGGER.exception("lanetag_klipper: Bluetooth signal %s", message.member)
        return None


class Characteristic(object):
    __slots__ = ("path", "uuid", "service_uuid", "flags")

    def __init__(self, path, uuid, service_uuid, flags):
        self.path = path
        self.uuid = uuid
        self.service_uuid = service_uuid
        self.flags = flags


class Link(object):
    """A connected scale: its characteristics, the ones notifying, and
    closed (set when BlueZ says the link is gone)."""

    def __init__(self, bluez, address, path):
        self.bluez = bluez
        self.address = address
        self.path = path
        self.name = ""
        self.closed = asyncio.Event()
        self.characteristics = []
        self.tare = None             # Renpho's command characteristic
        self._handlers = {}          # characteristic path -> callback(bytes)

    @classmethod
    async def connect(cls, bluez, address, timeout, services_timeout):
        link = cls(bluez, address, device_path(bluez.adapter, address))
        bluez.links[link.path] = link
        try:
            try:
                props = await bluez.get_all(link.path, DEVICE)
            except BluezError as exc:
                raise LinkError("BlueZ no longer knows %s (%s)" % (address, exc.name))
            if not props.get("Connected"):
                try:
                    await bluez.call(link.path, DEVICE, "Connect", timeout=timeout)
                except asyncio.TimeoutError:
                    raise LinkError("no answer from %s" % address)
                except BluezError as exc:
                    raise LinkError("could not connect to %s (%s)" % (address, exc.text or exc.name))
            await link._wait_services(services_timeout)
            props = await bluez.get_all(link.path, DEVICE)
            link.name = str(props.get("Name") or "")
            link._find(await bluez.objects())
        except BaseException:
            await link.close()
            raise
        return link

    async def _wait_services(self, timeout):
        loop = asyncio.get_event_loop()
        end = loop.time() + timeout
        while True:
            if self.closed.is_set():
                raise LinkError("%s dropped the link" % self.address)
            try:
                if await self.bluez.get(self.path, DEVICE, "ServicesResolved"):
                    return
            except BluezError as exc:
                raise LinkError("%s: %s" % (self.address, exc))
            if loop.time() > end:
                raise LinkError("%s did not list its services" % self.address)
            await asyncio.sleep(0.25)

    def _find(self, objects):
        prefix = self.path + "/"
        services = dict((p, i[GATT_SERVICE]) for p, i in objects.items()
                        if p.startswith(prefix) and GATT_SERVICE in i)
        for path, ifaces in sorted(objects.items()):
            if not path.startswith(prefix) or GATT_CHARACTERISTIC not in ifaces:
                continue
            props = ifaces[GATT_CHARACTERISTIC]
            service = services.get(props.get("Service"), {})
            char = Characteristic(path, str(props.get("UUID", "")).lower(),
                                  str(service.get("UUID", "")).lower(), list(props.get("Flags") or ()))
            self.characteristics.append(char)
            if _uuid_short(char.service_uuid) == scale_frames.RENPHO_SERVICE \
                    and _uuid_short(char.uuid) == scale_frames.RENPHO_COMMANDS:
                self.tare = char

    async def subscribe(self, char, callback):
        self._handlers[char.path] = callback
        await self.bluez.call(char.path, GATT_CHARACTERISTIC, "StartNotify")

    def value(self, char_path, data):
        callback = self._handlers.get(char_path)
        if callback is not None:
            callback(data)

    async def write(self, char, data):
        await self.bluez.call(char.path, GATT_CHARACTERISTIC, "WriteValue", "aya{sv}",
                              [bytes(bytearray(data)), {"type": Variant("s", "request")}], timeout=5.)

    async def close(self):
        """Stops the notifications and drops the link (both may already be
        gone)."""
        self.bluez.links.pop(self.path, None)
        for path in list(self._handlers):
            try:
                await self.bluez.call(path, GATT_CHARACTERISTIC, "StopNotify", timeout=3.)
            except Exception:
                pass
        self._handlers = {}
        try:
            await self.bluez.call(self.path, DEVICE, "Disconnect", timeout=5.)
        except Exception:
            pass


class ScaleDriver(object):
    """Runs the scale on BlueZ (run() is the thread's body)."""

    UNAVAILABLE_RETRY = 30.
    RETRY_PAUSE = 2.
    CONNECT_TIMEOUT = 20.
    SERVICES_TIMEOUT = 20.
    TICK = 0.5
    WRITE_TIMEOUT = 6.

    def __init__(self, tracker, adapter=None, bus_address=None):
        self.tracker = tracker
        self.adapter = adapter
        self.bus_address = bus_address
        self.loop = None
        self._task = None
        self._wake = None
        self._link = None
        self._stopping = False

    # The reader thread's side ----------------------------------------------

    def stop(self):
        self._stopping = True
        loop, task = self.loop, self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass         # the loop already closed

    def retarget(self):
        """The scale asked for changed: drop the link, search again."""
        loop = self.loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._wake_up)
            except RuntimeError:
                pass

    def tare(self):
        loop, link = self.loop, self._link
        if loop is None or link is None or link.tare is None:
            return "the scale is not connected"
        future = asyncio.run_coroutine_threadsafe(link.write(link.tare, scale_frames.RENPHO_TARE), loop)
        try:
            future.result(self.WRITE_TIMEOUT)
        except Exception as exc:
            future.cancel()
            return "the scale did not take the tare (%s)" % (str(exc) or type(exc).__name__)
        return ""

    # The thread ------------------------------------------------------------

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._wake = asyncio.Event()
        self._task = loop.create_task(self._main())
        self.loop = loop
        if self._stopping:
            self._task.cancel()
        try:
            loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass
        except Exception:
            LOGGER.exception("lanetag_klipper: Bluetooth scale stopped")
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()

    def _wake_up(self):
        self._wake.set()

    async def _sleep(self, seconds):
        """Waits, or less when woken (another scale asked for)."""
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    async def _ticker(self):
        while True:
            self.tracker.tick()
            await asyncio.sleep(self.TICK)

    async def _main(self):
        ticker = asyncio.ensure_future(self._ticker())
        try:
            while not self._stopping:
                try:
                    bluez = await Bluez.open(self.adapter, self.bus_address)
                except Unavailable as exc:
                    self.tracker.unavailable(str(exc))
                    await self._sleep(self.UNAVAILABLE_RETRY)
                    continue
                except asyncio.TimeoutError:
                    self.tracker.unavailable("BlueZ (bluetoothd) does not answer")
                    await self._sleep(self.UNAVAILABLE_RETRY)
                    continue
                try:
                    await self._serve(bluez)
                except Unavailable as exc:
                    self.tracker.unavailable(str(exc))
                    await self._sleep(self.UNAVAILABLE_RETRY)
                except (BluezError, asyncio.TimeoutError, LinkError) as exc:
                    LOGGER.warning("lanetag_klipper: Bluetooth scale: %s", str(exc) or type(exc).__name__)
                    self.tracker.failed(str(exc) or "BlueZ did not answer")
                    await self._sleep(self.RETRY_PAUSE)
                finally:
                    bluez.close()
        finally:
            ticker.cancel()

    async def _serve(self, bluez):
        LOGGER.info("lanetag_klipper: Bluetooth scale: looking for %s on %s",
                    self.tracker.wanted, bluez.adapter_name)
        while not self._stopping:
            self.tracker.searching(bluez.adapter_name)
            found = await self._held(bluez) or await self._search(bluez)
            if found is None:
                continue         # another scale asked for
            address, name = found
            self.tracker.connecting(address, name)
            LOGGER.info("lanetag_klipper: Bluetooth scale: found %s (%s), connecting", name or address, address)
            try:
                link = await Link.connect(bluez, address, self.CONNECT_TIMEOUT, self.SERVICES_TIMEOUT)
            except LinkError as exc:
                LOGGER.info("lanetag_klipper: Bluetooth scale: %s", exc)
                self.tracker.failed(str(exc))
                await self._sleep(self.RETRY_PAUSE)
                continue
            self._link = link
            try:
                if await self._listen(link):
                    # The name it was found by stays; a scale found by its
                    # address only takes the name it gives over the link.
                    self.tracker.connected(None if name else link.name, can_write_tare=link.tare is not None)
                    LOGGER.info("lanetag_klipper: Bluetooth scale %s connected (%s)", self.tracker.device, address)
                    await self._until_gone(link)
                else:
                    self.tracker.failed("%s sends nothing to listen to; it is not a scale LaneTag reads"
                                        % (link.name or address))
            finally:
                self._link = None
                await link.close()
                self.tracker.link_down()
            await self._sleep(self.RETRY_PAUSE)

    async def _held(self, bluez):
        """A scale BlueZ still holds connected (Klipper restarted while it
        was): (address, name), or None."""
        objects = await bluez.objects()
        prefix = bluez.adapter + "/"
        for path, ifaces in sorted(objects.items()):
            props = ifaces.get(DEVICE)
            if not path.startswith(prefix) or not props or not props.get("Connected"):
                continue
            address, name, _rssi, _uuids, companies = Bluez._advert(props)
            if self.tracker.is_wanted(name, address, companies):
                return address, name
        return None

    async def _search(self, bluez):
        """Searches until the scale asked for is heard: (address, name), or
        None when woken (another scale asked for)."""
        found = asyncio.get_event_loop().create_future()

        def heard(address, name, rssi, uuids, companies):
            if self.tracker.advert(address, name, rssi, uuids, companies) and not found.done():
                found.set_result((address, name))

        await bluez.forget(lambda address, name, _rssi, _uuids, companies:
                           self.tracker.is_wanted(name, address, companies))
        bluez.on_advert = heard
        await bluez.start_discovery()
        wake = asyncio.ensure_future(self._wake.wait())
        try:
            for advert in await bluez.seen():
                heard(*advert)
            await asyncio.wait([found, wake], return_when=asyncio.FIRST_COMPLETED)
            if found.done():
                return found.result()
            self._wake.clear()
            return None
        finally:
            wake.cancel()
            bluez.on_advert = None
            await bluez.stop_discovery()

    async def _listen(self, link):
        """Notifications on: every characteristic the scale notifies or
        indicates (each family uses its own). Returns how many."""
        listening = 0
        for char in link.characteristics:
            if char.service_uuid == scale_frames.TI_OAD:
                continue
            if "notify" not in char.flags and "indicate" not in char.flags:
                continue
            try:
                await link.subscribe(char, self.tracker.data)
                listening += 1
            except (BluezError, asyncio.TimeoutError) as exc:
                LOGGER.debug("lanetag_klipper: Bluetooth scale: no notifications from %s: %s", char.uuid, exc)
        return listening

    async def _until_gone(self, link):
        wake = asyncio.ensure_future(self._wake.wait())
        closed = asyncio.ensure_future(link.closed.wait())
        try:
            await asyncio.wait([wake, closed], return_when=asyncio.FIRST_COMPLETED)
        finally:
            wake.cancel()
            closed.cancel()
        self._wake.clear()
