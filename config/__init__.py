"""Configuration is process-local. HTTP clients cannot replace the hardware profile."""
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
import os

ROOT = Path(__file__).resolve().parents[1]


def lan_ip(value):
    addr = IPv4Address(value)
    return any(addr in IPv4Network(net) for net in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12"))


@dataclass(frozen=True)
class Settings:
    adapter: str = "none"
    control: bool = False
    low: int = 20
    high: int = 80
    ip: str = ""
    user: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    port: str = ""
    address: int = 11
    baud: int = 19200
    parity: str = "N"
    lan: str = ""
    db: str = str(ROOT / "data" / "boiler.sqlite3")

    def __post_init__(self):
        if self.adapter not in ("none", "demo", "otgateway", "nevoton"):
            raise ValueError("Неизвестный адаптер BOILER_ADAPTER.")
        if self.lan and not lan_ip(self.lan):
            raise ValueError("Для локального доступа укажите частный IPv4 самого ПК.")
        if self.control and (self.adapter not in ("otgateway", "nevoton")
                             or not 20 <= self.low < self.high <= 80):
            raise ValueError("Нужны реальный адаптер и согласованные пределы в интервале 20–80 °C.")
        if self.adapter == "otgateway":
            if not self.ip or not lan_ip(self.ip) or not self.user or ":" in self.user or not self.password:
                raise ValueError("Проверьте локальный IP и учётные данные OTGateway.")
        if self.adapter == "nevoton":
            if not self.port or "://" in self.port or self.parity not in ("N", "E", "O") or not 1 <= self.address <= 247:
                raise ValueError("Проверьте последовательный порт, адрес и чётность.")
            if self.baud not in (9600, 19200, 38400, 57600, 115200):
                raise ValueError("Проверьте скорость Modbus RTU.")

    @property
    def mode(self):
        if self.adapter in ("demo", "none"):
            return self.adapter
        return "control" if self.control else "monitor"

    @property
    def interval(self):
        return 2 if self.adapter == "otgateway" else 1

    @classmethod
    def from_env(cls, env=None):
        e = os.environ if env is None else env
        allow = e.get("BOILER_WRITE", "") == "YES"
        if allow and (not e.get("BOILER_MIN") or not e.get("BOILER_MAX")):
            raise ValueError("Задайте оба согласованных предела BOILER_MIN и BOILER_MAX.")
        return cls(adapter=e.get("BOILER_ADAPTER", "none"), control=allow,
                   low=int(e.get("BOILER_MIN", 20)), high=int(e.get("BOILER_MAX", 80)),
                   ip=e.get("OT_IP", ""), user=e.get("OT_USER", ""), password=e.get("OT_PASSWORD", ""),
                   port=e.get("RTU_PORT", ""), address=int(e.get("RTU_ADDRESS", 11)),
                   baud=int(e.get("RTU_BAUD", 19200)), parity=e.get("RTU_PARITY", "N"),
                   lan=e.get("BOILER_LAN_IP", ""), db=e.get("BOILER_DB", cls.db))
