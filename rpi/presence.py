#!/usr/bin/env python3
"""
Bluetooth presence detector.

Periodically pings known BT devices via l2ping and tracks their
present/absent state. Executes configurable shell commands on
state transitions.

Config file (JSON):
{
    "devices": {
        "AA:BB:CC:DD:EE:FF": {"name": "Mi movil", "on_arrive": "...", "on_leave": "..."}
    },
    "scan_interval": 15,
    "absent_threshold": 3
}
"""

import json
import logging
import re
import subprocess
import threading
import time
import urllib.request
import urllib.error
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_SCAN_INTERVAL = 15
DEFAULT_ABSENT_THRESHOLD = 3
DEFAULT_CONFIG_PATH = Path(__file__).parent / "presence_config.json"


@dataclass
class DeviceConfig:
    mac: str
    name: str = ""
    on_arrive: str = ""
    on_leave: str = ""


@dataclass
class DeviceState:
    config: DeviceConfig
    present: bool = False
    miss_count: int = 0
    last_seen: float = 0.0
    rssi: int | None = None


def _l2ping(mac: str, timeout: int = 5) -> bool:
    try:
        result = subprocess.run(
            ["l2ping", "-c", "1", "-t", str(timeout), mac],
            capture_output=True, text=True, timeout=timeout + 3,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return False


def _run_hook(cmd: str, device: DeviceConfig, event: str) -> None:
    if not cmd:
        return
    env_extra = {"BT_MAC": device.mac, "BT_NAME": device.name, "BT_EVENT": event}
    try:
        subprocess.Popen(cmd, shell=True, env={**dict(__import__("os").environ), **env_extra})
        log.info("Hook ejecutado (%s): %s", event, cmd)
    except OSError as e:
        log.error("Hook fallido (%s): %s — %s", event, cmd, e)


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


class HomeAssistantNotifier:
    def __init__(self, url: str, token: str, notify_service: str = ""):
        self._url = url.rstrip("/")
        self._token = token
        self._notify_service = notify_service

    def _request(self, method: str, path: str, data: dict | None = None) -> dict | None:
        body = json.dumps(data).encode() if data else None
        req = urllib.request.Request(
            f"{self._url}{path}",
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as e:
            log.error("HA request failed: %s %s — %s", method, path, e)
            return None

    def update_sensor(self, device: "DeviceConfig", present: bool) -> None:
        slug = _slugify(device.name) if device.name else _slugify(device.mac)
        entity_id = f"binary_sensor.bt_presence_{slug}"
        state = "on" if present else "off"
        self._request("POST", f"/api/states/{entity_id}", {
            "state": state,
            "attributes": {
                "friendly_name": f"BT {device.name or device.mac}",
                "device_class": "presence",
                "mac": device.mac,
                "source": "mando_bluetooth",
            },
        })
        log.debug("HA sensor %s → %s", entity_id, state)

    def send_notification(self, device: "DeviceConfig", event: str) -> None:
        if not self._notify_service:
            return
        if event == "arrive":
            message = f"{device.name or device.mac} ha llegado"
        else:
            message = f"{device.name or device.mac} se ha ido"

        service = self._notify_service
        if "." in service:
            domain, service_name = service.split(".", 1)
        else:
            domain, service_name = "notify", service

        self._request("POST", f"/api/services/{domain}/{service_name}", {
            "message": message,
            "title": "Presencia BT",
            "data": {"tag": f"bt_presence_{device.mac}"},
        })

    def on_state_change(self, device: "DeviceConfig", present: bool, event: str) -> None:
        self.update_sensor(device, present)
        self.send_notification(device, event)


class PresenceDetector:
    def __init__(
        self,
        devices: list[DeviceConfig],
        scan_interval: int = DEFAULT_SCAN_INTERVAL,
        absent_threshold: int = DEFAULT_ABSENT_THRESHOLD,
        ha_notifier: HomeAssistantNotifier | None = None,
    ):
        self._devices: dict[str, DeviceState] = {
            d.mac: DeviceState(config=d) for d in devices
        }
        self._interval = scan_interval
        self._threshold = absent_threshold
        self._ha = ha_notifier
        self._lock = threading.Lock()
        self._running = False
        self._thread: threading.Thread | None = None

    @classmethod
    def from_config(cls, path: str | Path = DEFAULT_CONFIG_PATH) -> "PresenceDetector":
        path = Path(path)
        if not path.exists():
            log.warning("Presence config not found: %s — detector disabled", path)
            return cls(devices=[])

        with open(path) as f:
            cfg = json.load(f)

        devices = []
        for mac, info in cfg.get("devices", {}).items():
            devices.append(DeviceConfig(
                mac=mac.upper(),
                name=info.get("name", mac),
                on_arrive=info.get("on_arrive", ""),
                on_leave=info.get("on_leave", ""),
            ))

        ha_notifier = None
        ha_cfg = cfg.get("home_assistant", {})
        if ha_cfg.get("url") and ha_cfg.get("token"):
            ha_notifier = HomeAssistantNotifier(
                url=ha_cfg["url"],
                token=ha_cfg["token"],
                notify_service=ha_cfg.get("notify_service", ""),
            )
            log.info("Home Assistant integration enabled: %s", ha_cfg["url"])

        return cls(
            devices=devices,
            scan_interval=cfg.get("scan_interval", DEFAULT_SCAN_INTERVAL),
            absent_threshold=cfg.get("absent_threshold", DEFAULT_ABSENT_THRESHOLD),
            ha_notifier=ha_notifier,
        )

    def start(self) -> None:
        if not self._devices:
            log.info("Presence detector: no devices configured, skipping")
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="presence")
        self._thread.start()
        macs = ", ".join(f"{s.config.name} ({s.config.mac})" for s in self._devices.values())
        log.info("Presence detector started — monitoring: %s (interval=%ds, threshold=%d)",
                 macs, self._interval, self._threshold)

    def stop(self) -> None:
        self._running = False

    def _loop(self) -> None:
        while self._running:
            for mac, state in self._devices.items():
                reachable = _l2ping(mac)
                self._update_state(state, reachable)
            time.sleep(self._interval)

    def _update_state(self, state: DeviceState, reachable: bool) -> None:
        with self._lock:
            if reachable:
                state.miss_count = 0
                state.last_seen = time.time()
                if not state.present:
                    state.present = True
                    log.info("PRESENTE: %s (%s)", state.config.name, state.config.mac)
                    _run_hook(state.config.on_arrive, state.config, "arrive")
                    if self._ha:
                        self._ha.on_state_change(state.config, True, "arrive")
            else:
                state.miss_count += 1
                if state.present and state.miss_count >= self._threshold:
                    state.present = False
                    log.info("AUSENTE: %s (%s) — %d pings fallidos",
                             state.config.name, state.config.mac, state.miss_count)
                    _run_hook(state.config.on_leave, state.config, "leave")
                    if self._ha:
                        self._ha.on_state_change(state.config, False, "leave")

    def get_status(self) -> dict:
        with self._lock:
            result = {}
            for mac, state in self._devices.items():
                result[mac] = {
                    "name": state.config.name,
                    "present": state.present,
                    "miss_count": state.miss_count,
                    "last_seen": state.last_seen,
                }
            return result

    def is_present(self, mac: str) -> bool | None:
        with self._lock:
            state = self._devices.get(mac.upper())
            if state is None:
                return None
            return state.present
