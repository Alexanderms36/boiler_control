"""OTGateway 2.x REST. Only the heating target may be changed."""
import time
import httpx
from .devices import DeviceError, boolean, numeric, operating

# Expected source type, purpose and engineering range for the default sensor slots.
SENSORS = {
    0: ("outside", 0, 0, -80, 90), 2: ("temp", 1, 2, -20, 120),
    3: ("return_temp", 2, 3, -20, 120), 5: ("dhw_temp", 3, 4, -20, 120),
    6: ("dhw_flow", 5, 5, 0, 999), 7: ("exhaust", 7, 7, -40, 1000),
    8: ("pressure", 9, 252, 0, 30), 9: ("modulation", 10, 8, 0, 100),
    10: ("power", 11, 249, 0, 500)
}


def obj(value):
    return value if isinstance(value, dict) else {}


class OTGateway:
    def __init__(self, cfg, transport=None):
        self.cfg = cfg
        self.http = httpx.AsyncClient(base_url="http://" + cfg.ip + "/api/",
            auth=(cfg.user, cfg.password), timeout=1.5, transport=transport,
            follow_redirects=False, trust_env=False, headers={"Accept":"application/json"})
        self.selected = {}
        self.updated = -100.
        self.last_uptime = None
        self.tick = 0.

    async def close(self):
        await self.http.aclose()

    async def request(self, path, payload=None):
        try:
            if payload is None:
                r = await self.http.get(path)
            else:
                r = await self.http.post(path, json=payload)
            if r.status_code in (401, 403):
                raise DeviceError("auth", "OTGateway не принял логин или пароль портала.")
            if r.status_code not in (200, 201) or len(r.content) > 131072:
                raise DeviceError("api", f"Ответ HTTP {r.status_code}. Сверьте версию API OTGateway.")
            result = r.json()
            if isinstance(result, dict) or (path == "sensors?detailed=1" and isinstance(result, list)):
                return result
        except httpx.HTTPError as ex:
            raise DeviceError("network", "Нет ответа ESP32. Проверьте питание, Wi-Fi и IP.") from ex
        except (ValueError, RecursionError):
            pass
        raise DeviceError("api", "Данные не соответствуют REST API OTGateway 2.x.")

    async def profile(self, full=False):
        if (await self.request("settings/system")).get("unit_system") != 0:
            raise DeviceError("units", "Проверьте единицы измерения OTGateway. Нужны °C.")
        if full or time.monotonic() - self.updated >= 60:
            # Partial or custom profiles must never silently swap the measured quantities.
            selected = {}
            for i, (name, kind, purpose, low, high) in SENSORS.items():
                try:
                    v = await self.request(f"sensor?id={i}")
                except DeviceError as exc:
                    if i != 2 and exc.code == "api":
                        continue
                    raise
                if v.get("enabled") is True and v.get("type") == kind and v.get("purpose") == purpose:
                    selected[i] = name, purpose, low, high
            if 2 not in selected:
                raise DeviceError("sensor", "Нужен включённый датчик подачи #3, REST ID 2, тип 1, назначение 2.")
            self.selected = selected
            self.updated = time.monotonic()

    async def readings(self):
        values = {}
        try:
            rows = await self.request("sensors?detailed=1")
        except DeviceError as exc:
            if exc.code != "api":
                raise
            rows = []
        for i, (name, purpose, lo, hi) in self.selected.items():
            raw = (rows[i] if i < len(rows) else None) if isinstance(rows, list) else rows.get(str(i))
            row = obj(raw)
            if row.get("enabled", True) is not True or row.get("purpose", purpose) != purpose:
                if i == 2:
                    raise DeviceError("sensor", "Изменился профиль датчика подачи.")
                continue
            if "connected" not in row:
                if i != 2:
                    continue
                row = await self.request("sensor/value?id=2")
            if row.get("connected") is True:
                values[name] = numeric(row.get("value"), lo, hi)
        return values

    async def read(self, preflight=False):
        await self.profile(preflight)
        cfg, native, pid, eq = {}, False, False, False
        if preflight:
            cfg = await self.request("settings/heating")
            native = obj((await self.request("settings/opentherm")).get("options")).get("native_otc")
            pid = (await self.request("settings/pid")).get("enabled")
            eq = (await self.request("settings/equitherm")).get("enabled")
        fields = await self.readings()
        v = await self.request("vars")
        master, slave = obj(v.get("master")), obj(v.get("slave"))
        uptime = numeric(master.get("uptime"), 0, 2**53)
        if slave.get("connected") is False:
            raise DeviceError("ot", "ESP32 доступна. Котёл не отвечает по OpenTherm.")
        if uptime is None or slave.get("connected") is not True or boolean(slave.get("flame")) is None:
            raise DeviceError("api", "Не подтверждены время работы, связь OT или статус пламени.")
        now = time.monotonic()
        if self.last_uptime is not None and uptime < self.last_uptime:
            self.updated, self.last_uptime = -100, None
            raise DeviceError("restart", "ESP32 перезапущена. Повторно проверяем конфигурацию.")
        if self.last_uptime != uptime:
            self.tick, self.last_uptime = now, uptime
        if now-self.tick >= 6:
            raise DeviceError("frozen", "Счётчик времени ESP32 остановился.")
        if fields.get("temp") is None:
            raise DeviceError("sensor", "Нет достоверного измерения температуры подачи.")
        h, water = obj(master.get("heating")), obj(master.get("dhw"))
        ch, dhw = obj(slave.get("heating")), obj(slave.get("dhw"))
        fault, diag = obj(slave.get("fault")), obj(slave.get("diag"))
        target = numeric(h.get("target_temp"), 0, 110) if h.get("smart_control") is False else None
        guard = [fault.get("active"), diag.get("active"), obj(master.get("emergency")).get("state"),
                 h.get("freezing"), h.get("overheat"), water.get("overheat"), dhw.get("active")]
        lo, hi = numeric(h.get("min_temp"), 0, 100), numeric(h.get("max_temp"), 1, 100)
        block = ""
        if fault.get("active") is True or diag.get("active") is True:
            block = "Котёл сообщает об ошибке или диагностике. Проверьте код на панели."
        elif target is None or any(x is not False for x in (native, pid, eq)):
            block = "Не подтверждено прямое управление температурой воды."
        elif any(x is True for x in guard):
            block = "Активен защитный режим или нагрев ГВС."
        elif (h.get("enabled") is not True or lo is None or hi is None or
              any(x is not False for x in guard)):
            block = "Нет разрешения отопления или неполные данные для записи."
        elif preflight and (cfg.get("target") != target or cfg.get("enabled") is not True or
                            numeric(cfg.get("min_temp"), 0, 100) is None or
                            numeric(cfg.get("max_temp"), 1, 100) is None):
            block = "Изменились настройки контроллера. Сверьте цель и границы."
        lower = [numeric(x.get("min_temp"), 0, 100) for x in (h, ch, cfg)]
        upper = [numeric(x.get("max_temp"), 1, 100) for x in (h, ch, cfg)]
        fields.update(target=target, flame=slave["flame"], uptime=uptime, block=block,
                      min=max([0]+[v for v in lower if v is not None]),
                      max=min([100]+[v for v in upper if v is not None]),
                      heating=boolean(ch.get("active")), dhw=boolean(dhw.get("active")),
                      operation=operating(ch.get("active"), dhw.get("active")),
                      heating_request=boolean(h.get("enabled")), dhw_request=boolean(water.get("enabled")),
                      fault=boolean(fault.get("active")), fault_code=numeric(fault.get("code"), 0, 65535),
                      diagnostic=boolean(diag.get("active")), diagnostic_code=numeric(diag.get("code"), 0, 65535),
                      calculated=numeric(h.get("setpoint_temp"), 0, 110))
        return fields

    async def set_target(self, value):
        if not self.cfg.control or type(value) is not int or not self.cfg.low <= value <= self.cfg.high:
            raise DeviceError("denied", "Запись не разрешена.")
        reply = await self.request("settings/heating", {"target":value})
        if reply.get("target") != value or (await self.request("settings/heating")).get("target") != value:
            raise DeviceError("verify", "OTGateway не подтвердил новую уставку.")
