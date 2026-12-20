"""One polling loop and one command path per device. All bus access is serialized."""
import asyncio
import math
import secrets
import sqlite3
import time
from collections import deque
from .devices import DeviceError, Demo
from .journal import Journal

STALE = 6000
UNKNOWN = "Результат команды неизвестен. Сверьте цель на контроллере и перезапустите сервер. Автоповтора нет."


def now():
    return time.time_ns() // 1_000_000


class Controller:
    def __init__(self, cfg, device):
        self.cfg, self.device = cfg, device
        self.epoch = now()
        self.token = secrets.token_urlsafe(32)
        self.store = Journal(cfg, self.epoch)
        self.mutex = asyncio.Lock()
        self.busy = self.uncertain = self.disk_error = False
        self.cooldown = self.version = 0
        self.last = self.stamp = self.seen = None
        self.issue = {"code":"starting", "message":"Ожидание первого ответа…"}
        self.history = deque(maxlen=1500)
        self.events = deque(maxlen=250)
        if cfg.adapter == "none":
            self.issue = {"code":"not_configured", "message":"Оборудование не настроено. Для демонстрации запустите python run.py demo."}
        if isinstance(device, Demo):
            for seconds in range(3600, 0, -5):
                self.point(self.epoch-1000*seconds, device.advance(3730-seconds))
        self.log("system", {"none":"Сервер запущен без оборудования", "demo":"Запущен симулятор",
                            "control":"Разрешена проверка команд", "monitor":"Запущено наблюдение"}[cfg.mode])

    def persist(self, method, *args):
        try:
            method(*args)
        except sqlite3.Error:
            if not self.disk_error:
                self.disk_error = True
                self.events.appendleft(dict(time=now(), type="lost", text="Ошибка журнала. Запись уставок заблокирована."))

    def log(self, kind, message):
        ts = now()
        self.events.appendleft(dict(time=ts, type=kind, text=message))
        self.persist(self.store.event, ts, kind, message)

    def point(self, ts, s):
        self.history.append([ts, s["temp"], s["target"], s["flame"]] if s else [ts, None, None, None])
        while self.history and ts-self.history[0][0] > 3605000:
            self.history.popleft()

    def lost(self, code, message):
        if not self.issue or self.issue["code"] != code:
            self.version += 1
            self.log("lost", message)
            self.point(now(), None)
            self.persist(self.store.sample, now(), code)
        self.issue = {"code":code, "message":message}

    def expire(self):
        if self.issue is None and (time.monotonic()-self.seen >= STALE/1000 or not 0 <= now()-self.stamp < STALE):
            self.lost("stale", "Данные устарели. Ждём новый ответ.")

    async def refresh(self, preflight=False):
        self.expire()
        try:
            s = await asyncio.wait_for(self.device.read(preflight), timeout=4.5)
        except DeviceError as exc:
            self.lost(exc.code, str(exc))
            return False
        except TimeoutError:
            self.lost("timeout", "Время опроса истекло. Повторяем чтение.")
            return False
        except Exception:
            self.lost("api", "Ошибка адаптера. Проверьте конфигурацию устройства.")
            return False
        self.expire()
        ts = now()
        cfg = self.cfg
        s["min"] = math.ceil(max(cfg.low, s["min"]))
        s["max"] = math.floor(min(cfg.high, s["max"]))
        if cfg.control and not s["block"]:
            if (s["target"] is None or not s["min"] <= s["target"] <= s["max"] or s["temp"] > s["max"]+5):
                s["block"] = "Проверьте согласованные границы и температуру подачи."
        old = self.last or {}
        if self.issue:
            self.log("online", "Получены первые показания" if not old else "Связь восстановлена")
            self.version += 1
        elif old.get("flame") != s["flame"]:
            self.log("burner", "Появилось пламя" if s["flame"] else "Пламя погасло")
        if old.get("block") != s["block"] and s["block"]:
            self.log("lost", s["block"])
        if old and old.get("target") != s["target"] and s["target"] is not None:
            self.log("target", f"Контроллер сообщает цель {s['target']} °C")
        if any(old.get(k) != s.get(k) for k in ("target","min","max","block","fault","fault_code","dhw")):
            self.version += 1
        if (not self.history or self.history[-1][1] is None or ts-self.history[-1][0] >= 4900
                or s["target"] != old.get("target") or s["flame"] != old.get("flame")):
            self.point(ts, s)
        self.last, self.stamp, self.seen, self.issue = s, ts, time.monotonic(), None
        self.persist(self.store.sample, ts, "online", s)
        return True

    async def poll(self):
        while True:
            start = time.monotonic()
            async with self.mutex:
                await self.refresh()
            await asyncio.sleep(max(0.1, self.cfg.interval - (time.monotonic()-start)))

    def lock_reason(self):
        self.expire()
        if self.issue:
            return "Нет свежих данных."
        if self.uncertain:
            return UNKNOWN
        if self.disk_error:
            return "Журнал недоступен. Проверьте место на диске."
        if self.last["block"]:
            return self.last["block"]
        if self.cfg.mode != "demo" and not self.cfg.control:
            return "Наблюдение. Изменения отключены."
        if self.cooldown > time.monotonic():
            return f"Пауза между командами — {math.ceil(self.cooldown-time.monotonic())} с."
        return ""

    def check(self, cmd):
        reason = self.lock_reason()
        if reason:
            raise DeviceError("denied", reason)
        if cmd.epoch != self.epoch or cmd.version != self.version:
            raise DeviceError("conflict", "Показания изменились. Подтвердите заново.")
        s, v = self.last, cmd.value
        if type(v) is not int or not s["min"] <= v <= s["max"] or (self.cfg.control and abs(v-s["target"]) > 3):
            raise DeviceError("bounds", "Превышены разрешённые границы или шаг.")
        if v == s["target"]:
            raise DeviceError("unchanged", "Это значение уже установлено.")

    async def command(self, cmd):
        if self.busy:
            raise DeviceError("busy", "Команда уже выполняется.")
        self.check(cmd)
        self.busy = True
        try:
            async with self.mutex:
                self.check(cmd)
                await self.refresh(preflight=True)
                self.check(cmd)
                previous = self.last["target"]
                self.version += 1
                try:
                    # No retry of a write, even on a timeout. Only readback can be repeated.
                    await asyncio.wait_for(self.device.set_target(cmd.value), timeout=4)
                    if not await self.refresh() or self.last["target"] != cmd.value:
                        raise DeviceError("verify", UNKNOWN)
                except (Exception, asyncio.CancelledError) as exc:
                    self.uncertain = True
                    self.log("lost", UNKNOWN)
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    raise DeviceError("unknown", UNKNOWN) from exc
                self.log("command", f"Контроллер подтвердил изменение с {previous} до {cmd.value} °C")
                if self.cfg.control:
                    self.cooldown = time.monotonic()+10
        except DeviceError as exc:
            if exc.code != "unknown":
                self.log("lost", str(exc))
            raise
        finally:
            self.busy = False

    async def simulate(self, paused):
        if self.cfg.mode != "demo" or self.busy:
            raise DeviceError("denied", "Симулятор недоступен.")
        async with self.mutex:
            self.device.online = not paused
            await self.refresh()

    def snapshot(self, local=True, panel=False):
        reason = self.lock_reason() if local else "По сети доступно только наблюдение."
        self.expire()
        current = self.last if self.issue is None else {}
        code = self.issue["code"] if self.issue else "online"
        result = dict(connection=code, connection_status=code, adapter=self.cfg.adapter,
                      supply_temperature=current.get("temp"), setpoint=current.get("target"),
                      flow_temperature_c=current.get("temp"), target_temperature_c=current.get("target"),
                      burner_on=current.get("flame"), telemetry=current, last_update=self.stamp,
                      mode=self.cfg.mode, issue=self.issue, lock=reason, busy=self.busy,
                      can_write=not reason and not self.busy, epoch=self.epoch, version=self.version,
                      interval=self.cfg.interval, now=now(), stale=STALE, local=local)
        if panel:
            history = list(self.history)
            if current:
                history.append([self.stamp, current["temp"], current["target"], current["flame"]])
            result.update(stamp=self.stamp, last=self.last, history=history, events=list(self.events),
                          demoPaused=self.cfg.mode=="demo" and not self.device.online,
                          csrf=self.token if local else None)
        return result
