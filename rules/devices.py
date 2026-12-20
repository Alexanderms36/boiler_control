"""Normalized telemetry. Unknown values stay None, including optional boolean flags."""
import math
import time
from typing import Protocol


class DeviceError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Device(Protocol):
    async def read(self, preflight: bool = False) -> dict: ...
    async def set_target(self, value: int) -> None: ...
    async def close(self) -> None: ...


def numeric(value, low=-100, high=250):
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        return None
    return value


def boolean(value):
    return value if type(value) is bool else None


def operating(heating, dhw):
    if dhw is True:
        return "Нагрев ГВС"
    if heating is True:
        return "Отопление"
    if heating is False and dhw is False:
        return "Ожидание"
    return None


class Demo:
    def __init__(self):
        self.target, self.temp, self.flame = 50, 43.8, True
        self.online = True
        self.sim_time = 0.0
        self.epoch = time.monotonic() - 3730

    def advance(self, position):
        # A hysteresis cycle for demonstration, not a thermodynamic model of a BAXI.
        step = min(3800, position - self.sim_time)
        self.sim_time = position
        while step > 0:
            dt = min(1, step)
            if self.temp > self.target + 0.65:
                self.flame = False
            if self.temp < self.target - 7.5:
                self.flame = True
            rate = .044 + .007 * max(0, self.target - self.temp) if self.flame else -.003 * (self.temp - 29)
            self.temp += dt * rate
            step -= dt
        return dict(temp=round(self.temp, 1), flame=self.flame, target=self.target, min=35, max=65,
                    heating=self.flame, dhw=False, block="", heating_request=True, dhw_request=False,
                    operation=operating(self.flame, False), return_temp=round(self.temp - 6, 1),
                    modulation=round(30 + max(0, self.target-self.temp)*3) if self.flame else 0,
                    pressure=1.4, fault=False, fault_code=0, diagnostic=False, diagnostic_code=0,
                    dhw_temp=None, outside=None, power=None, exhaust=None)

    async def read(self, preflight=False):
        if not self.online:
            raise DeviceError("ot", "Демообмен приостановлен. Восстановите его в разделе «Связь».")
        return self.advance(time.monotonic()-self.epoch)

    async def set_target(self, value):
        self.target = value

    async def close(self):
        pass


def create_device(cfg):
    if cfg.adapter == "demo":
        return Demo()
    if cfg.adapter == "otgateway":
        from .otgateway import OTGateway
        return OTGateway(cfg)
    if cfg.adapter == "nevoton":
        from .nevoton import Nevoton
        return Nevoton(cfg)
    return None
