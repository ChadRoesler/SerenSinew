"""seren_sinew.soma: the shapes, the bundle, the clients, and the contract with SerenSoma's own source.

The contract half runs when a SerenSoma checkout sits beside this repo (SerenCore/SerenSoma); the firmware
is C++, so its side is read from the source: every key its status and settings answers add must be a field
here, and the voice server's settings defaults must parse strictly as VoiceSettings.
"""
from __future__ import annotations

import ast
import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest

from seren_sinew.cluster.dtos import WireDrift, from_dict, to_dict
from seren_sinew.soma import (
    CAPABILITIES, MAX_BUNDLE, AppendageNight, Appendages, AppliedSettings, NightCap, NightSettings, RobotPower, RobotSettings, RobotConfigSource, RobotStatus,
    TouchFeed, TouchSpots, VoiceSettings, crc32_hex, pack, unpack,
)

# A real /api/status, 7 Nov 2026, with the token-free fields as they came.
STATUS = {
    "ok": True, "firmware": "1.6.2", "uptimeMs": 444000, "resetReason": "software",
    "leds": "000000000000431530431530431530431530000000000000431530431530431530431530",
    "rig": "0,0 0,0 0,0 0,0 -1", "resting": "", "held": "",   # held: firmware of 12 Nov 2026 on
    "facePush": "installed a new face: 88 files", "twitches": 3,
    "settings": {"dimmer": 100, "volume": 70, "brightness": 75, "night": None,
                 "applied": {"dimmer": 100, "volume": 70, "brightness": 75}},
    "config": {"token": "saved", "voice": "build"},   # firmware 0.2.0 on; older has none
    "batteryLevel": 100, "charging": True, "freeInternalHeap": 44459, "freePsram": 6000000,
    "yaw": 0, "pitch": 0, "face": "studio",
}
FEED = {
    "events": [
        {"seq": 1, "t": 1762560000.5, "t_ms": 400755, "ms": 450, "kind": "stroke", "way": "front_to_back",
         "showed": "loving", "scratching": False},
        {"seq": 2, "t": 1762560001.0, "t_ms": 401200, "ms": 0, "kind": "touch_spot", "index": 0, "spot": "boop",
         "showed": None},
    ],
    "last": 2, "hand": {"down": True, "from_ms": 400755, "to_ms": 419723},
}


def test_status_parses_strictly():
    s = from_dict(STATUS, RobotStatus, strict=True)
    assert s.settings.applied.volume == 70 and s.settings.night is None
    assert s.led(2) == (0x43, 0x15, 0x30) and s.led(0) == (0, 0, 0)
    assert to_dict(s) == {**STATUS, "power": None}   # this status is from before the firmware had a power block


def test_an_unknown_status_key_is_drift_when_strict_and_dropped_when_not():
    with pytest.raises(WireDrift, match="cameraOn"):
        from_dict({**STATUS, "cameraOn": True}, RobotStatus, strict=True)
    assert from_dict({**STATUS, "cameraOn": True}, RobotStatus).ok


def test_settings_with_a_night_cap():
    s = from_dict({"dimmer": 50, "volume": 70, "brightness": 75, "night": {"dimmer": 10, "volume": 20, "brightness": 30},
                   "applied": {"dimmer": 10, "volume": 20, "brightness": 30}}, RobotSettings, strict=True)
    assert s.night == NightCap(10, 20, 30) and s.applied == AppliedSettings(10, 20, 30)
    assert s.night.light == 100                     # a firmware from before appendages says nothing: no ceiling


def test_a_night_cap_carries_the_appendage_lights_ceiling():
    s = from_dict({"dimmer": 50, "volume": 70, "brightness": 75,
                   "night": {"dimmer": 10, "volume": 20, "brightness": 30, "light": 28},
                   "applied": {"dimmer": 10, "volume": 20, "brightness": 30}}, RobotSettings, strict=True)
    assert s.night == NightCap(10, 20, 30, 28)
    assert to_dict(NightCap(10, 20, 30, 28))["light"] == 28
    assert NightSettings().light == 28


# A "power" block in the firmware's shape and words. The battery, USB, temperature and current
# figures are a charging robot's; the rest are stand-ins, not a capture.
POWER = {"batteryMv": 4105, "usbMv": 4810, "systemMv": 4172, "chipTempC": 61.5, "usbGood": True,
         "batteryPresent": True, "inputLimited": False, "direction": "charging", "phase": "constant current",
         "raw": "2a22100900000012ca104c0b", "monitorMv": 4091, "monitorMa": -681.0}


def test_status_carries_the_power_chips_readings_when_it_has_them():
    s = from_dict({**STATUS, "power": POWER}, RobotStatus, strict=True)
    assert s.power.batteryMv == 4105 and s.power.monitorMa == -681.0 and not s.power.inputLimited
    bare = from_dict({**STATUS, "power": {k: v for k, v in POWER.items() if not k.startswith("monitor")}},
                     RobotStatus, strict=True)
    assert bare.power.monitorMa is None             # a body with no battery monitor of its own
    assert from_dict(STATUS, RobotStatus, strict=True).power is None


def test_touch_spots_with_and_without_head():
    t = from_dict({"spots": ["boop"], "head": {"scritch": {"pose": "laughing", "ms": 4000}}}, TouchSpots, strict=True)
    assert t.head["scritch"].pose == "laughing"
    assert from_dict({"spots": [], "head": None}, TouchSpots, strict=True).head is None


def test_touch_feed_keeps_what_a_kind_adds():
    f = from_dict(FEED, TouchFeed, strict=True)
    assert f.events[0].way == "front_to_back" and f.events[0].showed == "loving"
    assert f.events[1].spot == "boop" and f.hand.down and f.hand.to_ms == 419723
    novel = from_dict({**FEED["events"][0], "pressure": 3}, type(f.events[0]))
    assert novel.extra == {"pressure": 3}


def test_bundle_round_trip_and_limits():
    files = {"face.json": b"{}", "eye.bin": bytes(range(256)) * 4}
    blob = pack(files)
    assert unpack(blob) == files
    assert blob[0] == len("eye.bin")                 # name order: the same face is the same bytes
    assert crc32_hex(b"") == "00000000" and len(crc32_hex(blob)) == 8
    with pytest.raises(ValueError, match="robot holds"):
        pack({"big.bin": bytes(MAX_BUNDLE)})
    with pytest.raises(ValueError, match="file name"):
        pack({"dir/x.bin": b""})


# ── the clients, against a fake robot and a fake voice server ──────────────

def _run(coro):
    return asyncio.run(coro)


def test_robot_client_sends_its_token_and_reads_settings():
    httpx = pytest.importorskip("httpx")
    from seren_sinew.soma.client import SomaRobot
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("X-StackChan-Token"),
                     json.loads(request.content or b"null") if request.method == "POST" else None))
        if request.url.path == "/api/status":
            return httpx.Response(200, json=STATUS)
        return httpx.Response(200, json={"ok": True, "settings": STATUS["settings"]})

    async def go():
        robot = SomaRobot("http://bot:8080", "tok", transport=httpx.MockTransport(handler))
        st = await robot.status()
        s = await robot.settings(dimmer=40)
        await robot.night(NightCap(10, 20, 30))
        await robot.night(None)
        await robot.head(yaw=30)
        await robot.aclose()
        return st, s

    st, s = _run(go())
    assert st.face == "studio" and s.dimmer == 100
    assert all(h == "tok" for _, _, h, _ in seen)
    assert seen[1][1:] == ("/api/settings", "tok", {"dimmer": 40})
    assert seen[2][3] == {"night": {"dimmer": 10, "volume": 20, "brightness": 30, "light": 100}}
    assert seen[3][3] == {"night": None}
    assert seen[4][1:] == ("/api/head", "tok", {"speed": 150, "yaw": 30})      # pitch left where it is


def test_robot_client_sends_a_face_with_its_crc():
    httpx = pytest.importorskip("httpx")
    from seren_sinew.soma.client import SomaRobot
    got = {}

    def handler(request):
        got.update(path=request.url.path, crc=request.headers["X-Face-Crc32"], body=request.content)
        return httpx.Response(200, json={"ok": True})

    blob = pack({"face.json": b"{}"})

    async def go():
        robot = SomaRobot("http://bot:8080", "tok", transport=httpx.MockTransport(handler))
        await robot.send_face(blob)
        await robot.aclose()

    _run(go())
    assert got == {"path": "/api/face", "crc": crc32_hex(blob), "body": blob}


def test_voice_client_bearer_and_settings():
    httpx = pytest.importorskip("httpx")
    from seren_sinew.soma.client import SomaVoice
    seen = []
    defaults = {**to_dict(VoiceSettings()), "night_now": False}

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("Authorization")))
        if request.url.path == "/touch":
            assert request.url.params["after"] == "7"
            return httpx.Response(200, json=FEED)
        return httpx.Response(200, json=defaults)

    async def go():
        voice = SomaVoice("http://127.0.0.1:7480", "vt", transport=httpx.MockTransport(handler))
        s = await voice.set_settings({"night": {"enabled": True}})
        f = await voice.touch(after=7)
        await voice.aclose()
        return s, f

    s, f = _run(go())
    assert isinstance(s.night, NightSettings) and f.last == 2
    assert all(a == "Bearer vt" for _, _, a in seen)


# ── the contract with SerenSoma's own source ───────────────────────────────

SOMA = Path(__file__).resolve().parents[3] / "SerenSoma"
FIRMWARE = SOMA / "firmware" / "main" / "hal" / "hal_control_server.cpp"
VOICE = SOMA / "SerenSoma" / "seren_soma" / "voice.py"


def _function(source: str, signature: str) -> str:
    start = source.index(signature)
    depth, i = 0, source.index("{", start)
    for j in range(i, len(source)):
        depth += {"{": 1, "}": -1}.get(source[j], 0)
        if depth == 0:
            return source[i:j + 1]
    raise AssertionError(f"{signature} never closes")


def _keys(body: str, obj: str) -> set[str]:
    return set(re.findall(r'cJSON_Add\w+ToObject\(\s*' + obj + r'\s*,\s*"(\w+)"', body))


@pytest.mark.skipif(not FIRMWARE.exists(), reason="no SerenSoma checkout beside this one")
def test_every_key_the_firmware_sends_is_a_field():
    src = FIRMWARE.read_text(encoding="utf-8")
    status = _function(src, "esp_err_t handle_status(httpd_req_t* req)")
    settings = _function(src, "void add_settings(cJSON* root)")
    fields = lambda dto: {f for f in dto.__dataclass_fields__}  # noqa: E731
    assert _keys(status, "root") <= fields(RobotStatus), _keys(status, "root") - fields(RobotStatus)
    assert _keys(settings, "root") == {"settings", "config"}
    assert _keys(settings, "c") == fields(RobotConfigSource)
    assert _keys(settings, "s") <= fields(RobotSettings), _keys(settings, "s") - fields(RobotSettings)
    # appendages: the night map by name. GOING-TO: the firmware that reads it comes in the same deploy
    # that drops `light`; until then it's the one field here the firmware doesn't send yet.
    assert _keys(settings, "n") == fields(NightCap) - {"appendages"}
    assert _keys(settings, "a") == fields(AppliedSettings)
    assert _keys(status, "power") == fields(RobotPower), _keys(status, "power") ^ fields(RobotPower)


@pytest.mark.skipif(not VOICE.exists(), reason="no SerenSoma checkout beside this one")
def test_the_voice_servers_settings_parse_strictly():
    tree = ast.parse(VOICE.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "DEFAULT_SETTINGS")
    defaults = ast.literal_eval(node.value)
    s = from_dict({**defaults, "night_now": None}, VoiceSettings, strict=True)
    # and the other way: every field here is one the server knows, so a console can't send one it would refuse
    assert {k for k in to_dict(s) if k != "night_now"} == set(defaults)
    for section in defaults:
        assert set(to_dict(getattr(s, section))) == set(defaults[section]), section
    # the shapes' own defaults are the server's
    assert {k: v for k, v in to_dict(VoiceSettings()).items() if k != "night_now"} == defaults


@pytest.mark.skipif(not VOICE.exists(), reason="no SerenSoma checkout beside this one")
def test_the_touch_feed_keys_are_fields():
    src = VOICE.read_text(encoding="utf-8")
    feed = src[src.index("async def touch_feed"):src.index("async def status")]
    from seren_sinew.soma import TouchEvent
    for key in ("events", "last", "hand"):
        assert f'"{key}"' in feed, key
    # Every append into the feed, each read on its own (a touch's, and a button's since 30 Nov 2026), plus the
    # dict a button event is built from just above its append.
    appends = re.findall(r"self\.feed\.append\((\{.*?\})\)", src, re.S)
    assert len(appends) >= 2, "expected the touch append and the button append"
    built = re.findall(r'e = (\{"kind": "button".*?\})\n', src, re.S)
    assert built, "expected the button event's dict"
    for text in appends + built:
        for key in re.findall(r'"(\w+)":', text):
            assert key in TouchEvent.__dataclass_fields__, key


def test_a_token_source_is_asked_again_on_a_401_and_the_request_retried():
    httpx = pytest.importorskip("httpx")
    from seren_sinew.soma.client import SomaRobot, SomaVoice
    held = {"robot": "old", "voice": "old"}       # what's on disk; the servers only take "new"
    asked = {"robot": 0, "voice": 0}
    seen = []

    def source(side):
        def read():
            asked[side] += 1
            return held[side]
        return read

    def handler(request):
        tok = request.headers.get("X-StackChan-Token") or request.headers.get("Authorization", "")
        seen.append((request.url.path, tok, request.content))
        if tok.endswith("new"):
            return httpx.Response(200, json=STATUS if request.url.path.endswith("status") else
                                  {"ok": True, "settings": STATUS["settings"]})
        return httpx.Response(401, text="bad token")

    async def go():
        robot = SomaRobot("http://bot:8080", source("robot"), transport=httpx.MockTransport(handler))
        voice = SomaVoice("http://v:7480", source("voice"), transport=httpx.MockTransport(handler))
        held["robot"] = "new"                        # rotated under a running client
        st = await robot.settings(dimmer=40)          # 401 with old, re-read, retried with new
        again = await robot.status()                  # new from the start now: no second read
        try:
            await voice.status()                      # still old on disk: one 401, no loop
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
        await robot.aclose()
        await voice.aclose()
        return st, again, code

    st, again, code = _run(go())
    assert st.dimmer == 100 and again.face == "studio" and code == 401
    assert asked == {"robot": 2, "voice": 2}         # once at start, once on the 401
    assert seen[0][1] == "old" and seen[1][1] == "new" and seen[0][2] == seen[1][2]   # same body, resent
    assert sum(1 for p, t, _ in seen if p == "/status" and "Bearer" in t) == 1        # voice: one try, then the 401


def test_a_plain_string_token_is_never_retried():
    httpx = pytest.importorskip("httpx")
    from seren_sinew.soma.client import SomaRobot
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(401)

    async def go():
        robot = SomaRobot("http://bot:8080", "tok", transport=httpx.MockTransport(handler))
        try:
            await robot.status()
        except httpx.HTTPStatusError:
            pass
        await robot.aclose()
    _run(go())
    assert len(calls) == 1


def test_token_file_reads_the_file_each_time(tmp_path):
    from seren_sinew.soma.client import token_file
    f = tmp_path / "t"
    read = token_file(f)
    assert read() == ""                    # not there yet: no token, not an error
    f.write_text("one\n")
    assert read() == "one"
    f.write_text("two")
    assert read() == "two"


def test_voice_client_sets_a_robot_up_and_fetches_a_card():
    httpx = pytest.importorskip("httpx")
    from seren_sinew.soma.client import SomaVoice
    seen = []

    def handler(request):
        seen.append((request.url.path, json.loads(request.content)))
        if request.url.path == "/robot/config":
            return httpx.Response(200, json={"ok": True, "changed": ["voice", "token"], "rebooting": True,
                                             "token_rotated": True})
        return httpx.Response(200, text="voice: \"x\"\ntoken: \"t\"\n")

    async def go():
        voice = SomaVoice("http://v:7480", "vt", transport=httpx.MockTransport(handler))
        done = await voice.setup_robot({"voice": "auto"}, rotate_token=True)
        card = await voice.robot_card({"wifi": {"ssid": "Home", "password": "pw"}})
        await voice.aclose()
        return done, card

    done, card = _run(go())
    assert done["changed"] == ["voice", "token"] and card.startswith("voice:")
    assert seen[0] == ("/robot/config", {"voice": "auto", "rotate_token": True, "reboot": True})
    assert seen[1] == ("/robot/soma.yaml", {"wifi": {"ssid": "Home", "password": "pw"}})


def test_voice_client_firmware_calls():
    httpx = pytest.importorskip("httpx")
    from seren_sinew.soma.client import SomaVoice
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, dict(request.url.params), request.content))
        return httpx.Response(200, json={"ok": True})

    async def go():
        voice = SomaVoice("http://v:7480", "vt", transport=httpx.MockTransport(handler))
        await voice.firmware()
        await voice.fetch_firmware()
        await voice.upload_firmware("0.2.0-mine", b"\xe9image")
        await voice.install_firmware("0.2.0-mine")
        await voice.aclose()
    _run(go())
    assert [s[:2] for s in seen] == [("GET", "/firmware"), ("POST", "/firmware/fetch"),
                                     ("PUT", "/firmware/upload"), ("POST", "/firmware/install")]
    assert seen[1][3] == b'{"version":"latest"}' or json.loads(seen[1][3]) == {"version": "latest"}
    assert seen[2][2] == {"version": "0.2.0-mine"} and seen[2][3] == b"\xe9image"
    assert json.loads(seen[3][3]) == {"version": "0.2.0-mine", "reboot": True}


def test_touch_spots_carry_the_faces_sounds_and_buildups():
    t = from_dict({"spots": [], "head": None, "sounds": ["gasp"],
                   "buildups": {"tip": {"touch": "scratching", "seconds": 15, "gap": 3, "rest": 120, "pose": "surprised",
                                        "holdMs": 4000, "after": "relaxed", "afterMs": 5000, "flash": [168, 0, 111],
                                        "sound": "gasp"}}}, TouchSpots, strict=True)
    assert t.sounds == ["gasp"] and t.buildups["tip"].pose == "surprised" and t.buildups["tip"].flash == [168, 0, 111]
    old = from_dict({"spots": ["boop"]}, TouchSpots, strict=True)        # firmware before 0.6
    assert old.sounds == [] and old.buildups is None


@pytest.mark.skipif(not FIRMWARE.exists(), reason="no SerenSoma checkout beside this one")
def test_every_key_touch_spots_sends_is_a_field():
    src = FIRMWARE.read_text(encoding="utf-8")
    spots = _function(src, "esp_err_t handle_touch_spots(httpd_req_t* req)")
    assert _keys(spots, "root") <= set(TouchSpots.__dataclass_fields__), _keys(spots, "root") - set(TouchSpots.__dataclass_fields__)
    assert {"spots", "sounds", "buildups"} <= _keys(spots, "root")


def test_robot_client_plays_a_sound():
    httpx = pytest.importorskip("httpx")
    from seren_sinew.soma.client import SomaRobot
    seen = []

    def handler(request):
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"ok": True, "bytes": 1285})

    async def go():
        robot = SomaRobot("http://bot:8080", "tok", transport=httpx.MockTransport(handler))
        await robot.sound("gasp")
        await robot.aclose()
    _run(go())
    assert seen == [("/api/sound", {"name": "gasp"})]


# ── hearing, and back and forth (seren-soma 1.4) ────────────────────────────

def test_voice_client_hears_and_runs_back_and_forth():
    httpx = pytest.importorskip("httpx")
    from seren_sinew.soma import Heard, TalkState
    from seren_sinew.soma.client import SomaVoice
    seen = []

    def handler(request):
        body = json.loads(request.content) if request.content else None
        seen.append((request.method, request.url.path, dict(request.url.params), body))
        if request.url.path == "/heard":
            return httpx.Response(200, json={"entries": [{"t": 1794549131.44, "seconds": 2.3, "text": "you call that a combo"}],
                                             "last": 1794549131.44, "now": 1794549133.0})
        return httpx.Response(200, json={"on": body is not None and "minutes" in body, "until": 1794550000.0, "voice": "held",
                                         "channel_open": True, "listening": True, "minutes_range": [1, 180]})

    async def go():
        voice = SomaVoice("http://v:7480", "vt", transport=httpx.MockTransport(handler))
        heard = await voice.heard(after=1794549000.5, wait=20)
        on = await voice.set_talk(minutes=30)
        off = await voice.set_talk()
        state = await voice.talk()
        await voice.aclose()
        return heard, on, off, state

    heard, on, off, state = _run(go())
    assert isinstance(heard, Heard) and heard.entries[0].text == "you call that a combo" and heard.last == 1794549131.44
    assert isinstance(on, TalkState) and on.on is True and off.on is False and state.voice == "held"
    assert seen[0] == ("GET", "/heard", {"after": "1794549000.5", "wait": "20.0"}, None)
    assert seen[1][3] == {"minutes": 30} and seen[2][3] == {"on": False} and seen[3][:2] == ("GET", "/talk")


@pytest.mark.skipif(not VOICE.exists(), reason="no SerenSoma checkout beside this one")
def test_what_the_voice_server_sends_for_heard_and_talk_are_fields():
    from seren_sinew.soma import Heard, HeardLine, TalkState
    src = VOICE.read_text(encoding="utf-8")
    heard = src[src.index("async def heard_route"):src.index("async def voice_timing")]
    answer = heard[heard.index("return web.json_response("):]
    assert set(re.findall(r'"(\w+)":', answer)) == set(Heard.__dataclass_fields__)
    line = src[src.index("self.heard_recent = (self.heard_recent + [{"):]
    line = line[:line.index("}")]
    assert set(re.findall(r'"(\w+)":', line)) == set(HeardLine.__dataclass_fields__)
    talk = src[src.index("def talk_state"):src.index("async def talk_get")]
    assert set(re.findall(r'"(\w+)":', talk)) == set(TalkState.__dataclass_fields__)


# ── appendages ──────────────────────────────────────────────────────────────

# GET /api/appendages in the first slice's shape (firmware 0.0.0-dev.1119.1251), keys as
# hal_appendages.cpp adds them; the numbers are a level-20 light, not a capture.
APPENDAGES_FIRST_SLICE = {"ok": True, "appendages": [
    {"name": "light", "kind": "flashlight", "pins": {"en": 9}, "ok": True,
     "state": {"on": True, "level": 20, "steady": False, "lightPercent": 1.6, "onPercent": 0.9, "hz": 236,
               "pulseUs": 86, "msLeft": 41},
     "actions": ["on", "off", "level", "chop"]},
]}

# The same robot once appendage files are built: a pwm light, an i2c fan, and one refused.
APPENDAGES = {"ok": True, "kinds": ["switch", "pwm", "i2c", "button", "llm"], "appendages": [
    {"name": "light", "kind": "pwm", "ok": True, "provides": ["light"], "pins": {"en": 9},
     "file": "m5-flashlight-u152", "actions": ["on", "off", "level"],
     "state": {"on": False, "msLeft": 0}, "night": {"default": 28, "holding": 28}},
    {"name": "fan", "kind": "i2c", "ok": True, "provides": ["airflow"], "pins": {},
     "file": "m5-module-fan-v11", "actions": ["on", "off", "level"],
     "state": {"on": True, "level": 20, "asked": 30, "msLeft": 290000, "rpm": 3720},
     "night": {"default": 20, "holding": 20}},
    {"name": "lamp2", "kind": "pwm", "ok": False, "provides": ["light", "smoke"], "pins": {"en": 9},
     "error": "pin 9 is claimed by light too; both are refused"},
]}


def test_the_first_slices_appendages_parse_strictly():
    a = from_dict(APPENDAGES_FIRST_SLICE, Appendages, strict=True)
    light = a.appendages[0]
    assert light.ok and light.pins == {"en": 9} and light.state.level == 20
    assert light.state.extra["lightPercent"] == 1.6     # a kind's own readings ride in extra
    assert light.provides == [] and a.providing("light") is None   # the first slice says nothing it provides


def test_appendages_are_found_by_what_they_provide_not_by_name():
    a = from_dict(APPENDAGES, Appendages, strict=True)
    assert a.providing("light").name == "light"
    assert a.providing("airflow").name == "fan" and a.providing("airflow").state.extra == {"rpm": 3720}
    assert a.providing("smoke") is None                  # only lamp2 says smoke, and it was refused
    assert a.providing("light", prefer="lamp2").name == "light"   # a refused one is never picked
    assert a.appendages[1].state.asked == 30             # the night ceiling held the fan at 20
    assert "light" in CAPABILITIES and "smoke" not in CAPABILITIES


def test_every_appendage_that_takes_a_ceiling_is_listed_with_its_default():
    c = from_dict(APPENDAGES, Appendages, strict=True).ceilings()
    assert c == {"light": AppendageNight(28, 28), "fan": AppendageNight(20, 20)}


def test_night_ceilings_go_by_appendage_name():
    cap = NightCap(10, 20, 30, appendages={"light": 28, "fan": 20})
    assert to_dict(cap)["appendages"] == {"light": 28, "fan": 20}
    s = from_dict({"dimmer": 50, "volume": 70, "brightness": 75,
                   "night": {"dimmer": 10, "volume": 20, "brightness": 30, "appendages": {"fan": 20}},
                   "applied": {"dimmer": 10, "volume": 20, "brightness": 30}}, RobotSettings, strict=True)
    assert s.night.appendages == {"fan": 20} and s.night.light == 100
    assert NightSettings().appendages == {}               # nobody set one: each holds its file's default
    v = from_dict({"night": {"appendages": {"light": 32}}}, VoiceSettings, strict=True)
    assert v.night.appendages == {"light": 32}


def test_robot_client_reads_appendages_and_runs_an_action():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, json.loads(request.content or b"null")))
        if request.method == "GET":
            return httpx.Response(200, json=APPENDAGES)
        return httpx.Response(200, json={"ok": True, "name": "fan", "state": {"on": True, "level": 20}})

    async def go():
        from seren_sinew.soma.client import SomaRobot
        robot = SomaRobot("http://bot:8080", "tok", transport=httpx.MockTransport(handler))
        got = await robot.appendages(), await robot.appendage("fan", "level", level=20, ms=60000)
        await robot.aclose()
        return got

    a, answer = _run(go())
    assert a.providing("airflow").name == "fan" and answer["state"]["level"] == 20
    assert seen[1] == ("POST", "/api/appendages/fan", {"action": "level", "level": 20, "ms": 60000})


# ── bodies (SerenSoma docs/bodies.md, step 1) ───────────────────────────────

BODIES = {"driven": "one", "note": "Occupancy is kept, not acted on yet: every voice still goes to wren until step 2.",
          "bodies": [
              {"name": "one", "url": "http://192.168.0.201:8080", "occupant": "wren", "bench": False,
               "added": 1795400000.0, "driven": True, "vacant": False, "step": "driven: this is the robot Soma talks to"},
              {"name": "bench", "url": "http://192.168.0.202:8080", "occupant": None, "bench": True,
               "added": 1795400100.0, "driven": False, "vacant": True, "step": "listed, not driven yet"},
          ]}


def test_the_body_table_parses_strictly_and_finds_what_a_mind_wears():
    from seren_sinew.soma import Bodies
    t = from_dict(BODIES, Bodies, strict=True)
    assert t.driven == "one" and [b.name for b in t.worn_by("wren")] == ["one"]
    assert t.get("bench").vacant and t.get("bench").occupant is None and t.get("nobody") is None


def test_the_voice_client_reads_bodies_and_moves_an_occupant():
    from seren_sinew.soma.client import SomaVoice
    from seren_sinew.soma import Bodies
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, json.loads(request.content or b"null")))
        return httpx.Response(200, json=BODIES)

    async def go():
        voice = SomaVoice("http://127.0.0.1:7480", "vt", transport=httpx.MockTransport(handler))
        got = await voice.bodies(), await voice.embody("bench", None)
        await voice.aclose()
        return got

    t, after = _run(go())
    assert isinstance(t, Bodies) and isinstance(after, Bodies)
    assert seen[1] == ("POST", "/bodies/bench", {"occupant": None})


def test_a_button_press_is_a_touch_feed_event_of_its_own_kind():
    from seren_sinew.soma import TouchFeed
    feed = from_dict({"events": [{"seq": 9, "t": 1.0, "kind": "button", "name": "key", "edge": "release",
                                  "t_ms": 5000, "ms": 240, "showed": None}], "last": 9}, TouchFeed, strict=True)
    e = feed.events[0]
    assert e.kind == "button" and e.name == "key" and e.edge == "release" and e.ms == 240 and not e.extra
