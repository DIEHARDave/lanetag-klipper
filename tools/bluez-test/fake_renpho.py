"""A fake Renpho ES-SNG01 on a BlueZ adapter (a btvirt virtual controller):
advertises ES-SNG01 with Renpho's company id and service 1A10, notifies
weight frames on 1A12 (765 g: three live frames, then settled every 0.5 s),
takes the tare on 1A11 (then 0 g), drops the link 5 s after a tare so the
client's reconnect can be watched, and advertises again after every link
(btvirt doesn't by itself). README.md has the setup. Run as root:
  venv/bin/python fake_renpho.py hci1"""

import asyncio
import sys

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method

ADAPTER = "/org/bluez/" + (sys.argv[1] if len(sys.argv) > 1 else "hci1")
APP = "/com/lanetag/fake"
SVC = APP + "/service0"
NOTIFY = SVC + "/char0"
CMD = SVC + "/char1"
ADV = "/com/lanetag/adv0"
TARE = bytes([0x55, 0xAA, 0x97, 0x00, 0x01, 0x01, 0x98])


def uuid16(n):
    return "0000%04x-0000-1000-8000-00805f9b34fb" % n


def renpho(grams, settled):
    frame = bytearray([0x55, 0xAA, 0x10 if settled else 0x14, 0x00, 0x04]) + (grams & 0xFFFFFFFF).to_bytes(4, "big")
    frame.append(sum(frame) & 0xFF)
    return bytes(frame)


def log(*args):
    print("[fake]", *args, flush=True)


class Service(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.GattService1")

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return uuid16(0x1A10)

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> "b":
        return True


class Char(ServiceInterface):
    def __init__(self, uuid, flags, on_write=None):
        super().__init__("org.bluez.GattCharacteristic1")
        self._uuid, self._flags, self._value = uuid, flags, b""
        self.notifying = False
        self.on_write = on_write

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return self._uuid

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> "o":
        return SVC

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> "as":
        return self._flags

    @dbus_property(access=PropertyAccess.READ)
    def Value(self) -> "ay":
        return self._value

    @method()
    def ReadValue(self, options: "a{sv}") -> "ay":
        return self._value

    @method()
    def WriteValue(self, value: "ay", options: "a{sv}"):
        log("write", bytes(value).hex(), dict((k, v.value) for k, v in options.items()))
        if self.on_write:
            self.on_write(bytes(value))

    @method()
    def StartNotify(self):
        log("StartNotify", self._uuid)
        self.notifying = True

    @method()
    def StopNotify(self):
        log("StopNotify", self._uuid)
        self.notifying = False

    def send(self, data):
        self._value = data
        self.emit_properties_changed({"Value": data})


class Advert(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.LEAdvertisement1")

    @method()
    def Release(self):
        log("advert released")

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "peripheral"

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> "s":
        return "ES-SNG01"

    @dbus_property(access=PropertyAccess.READ)
    def ServiceUUIDs(self) -> "as":
        return [uuid16(0x1A10)]

    @dbus_property(access=PropertyAccess.READ)
    def ManufacturerData(self) -> "a{qv}":
        return {0x1A10: Variant("ay", b"\x01\x02")}


async def call(bus, path, interface, member, signature="", body=()):
    reply = await bus.call(Message(destination="org.bluez", path=path, interface=interface, member=member,
                                   signature=signature, body=list(body)))
    if reply.message_type == MessageType.ERROR:
        raise RuntimeError("%s %s" % (reply.error_name, reply.body))
    return reply.body


async def main():
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    state = {"offset": 0, "drop_at": None}
    loop = asyncio.get_running_loop()

    def tared(value):
        if value == TARE:
            state["offset"] = 765
            state["drop_at"] = loop.time() + 5
            log("tare taken: pan reads 0 g; dropping the link in 5 s")

    weights = Char(uuid16(0x1A12), ["notify"])
    commands = Char(uuid16(0x1A11), ["write", "write-without-response"], tared)
    bus.export(APP, ServiceInterface("org.lanetag.Fake"))
    bus.export(SVC, Service())
    bus.export(NOTIFY, weights)
    bus.export(CMD, commands)
    bus.export(ADV, Advert())
    await call(bus, ADAPTER, "org.bluez.GattManager1", "RegisterApplication", "oa{sv}", [APP, {}])
    await call(bus, ADAPTER, "org.bluez.LEAdvertisingManager1", "RegisterAdvertisement", "oa{sv}", [ADV, {}])
    log("advertising ES-SNG01 on", ADAPTER)
    sent = 0
    was_linked = False
    while True:
        await asyncio.sleep(0.5)
        objects = (await call(bus, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"))[0]
        linked = any(path.startswith(ADAPTER + "/") and ifaces.get("org.bluez.Device1")
                     and ifaces["org.bluez.Device1"]["Connected"].value for path, ifaces in objects.items())
        if was_linked and not linked:
            # A real scale advertises again after a link; btvirt's controller
            # doesn't, so the advertisement is registered anew.
            await asyncio.sleep(0.5)
            await call(bus, ADAPTER, "org.bluez.LEAdvertisingManager1", "UnregisterAdvertisement", "o", [ADV])
            await call(bus, ADAPTER, "org.bluez.LEAdvertisingManager1", "RegisterAdvertisement", "oa{sv}", [ADV, {}])
            log("link ended: advertising again")
            state["offset"] = 0
        was_linked = linked
        if not weights.notifying:
            sent = 0
            continue
        grams = 765 - state["offset"]
        weights.send(renpho(grams, settled=sent >= 3))
        sent += 1
        if state["drop_at"] is not None and loop.time() > state["drop_at"]:
            state["drop_at"] = None
            objects = (await call(bus, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"))[0]
            for path, ifaces in objects.items():
                dev = ifaces.get("org.bluez.Device1")
                if path.startswith(ADAPTER + "/") and dev and dev["Connected"].value:
                    log("dropping the link to", dev["Address"].value)
                    await call(bus, path, "org.bluez.Device1", "Disconnect")
            weights.notifying = False


asyncio.run(main())
