"""On-disk observation log and the parameter map used for the lab checklist."""
from datetime import datetime, timezone
from pathlib import Path
import csv
import io
import json
import sqlite3

# key, description, units, OTGateway REST field, NEVOTON address. I=FC04 H=FC03/06
FIELDS = [
    ("temp","Подача","°C","sensor 2","I207"),
    ("target","Уставка отопления","°C","heating.target","H203"),
    ("flame","Пламя","да/нет","slave.flame","I205.3"),
    ("heating","Контур отопления активен","да/нет","slave.heating.active","I205.1"),
    ("dhw","Контур ГВС активен","да/нет","slave.dhw.active","I205.2"),
    ("heating_request","Разрешение отопления","да/нет","master.heating.enabled","I205.8"),
    ("dhw_request","Разрешение ГВС","да/нет","master.dhw.enabled","I205.9"),
    ("operation","Режим","текст","slave.*.active¹","H212"),
    ("return_temp","Обратка","°C","sensor 3","I216"),
    ("dhw_temp","Температура ГВС","°C","sensor 5","I208, I219"),
    ("modulation","Модуляция","%","sensor 9","I209"),
    ("pressure","Давление","бар","sensor 8","I210 / 10"),
    ("outside","На улице","°C","sensor 0","I211 / 10 − 100"),
    ("power","Мощность","кВт","sensor 10","—"),
    ("exhaust","Дымовые газы","°C","sensor 7","I224"),
    ("dhw_flow","Расход ГВС","л/мин","sensor 6","—"),
    ("tank","Бойлер","°C","—","I220"),
    ("calculated","Расчётное задание","°C","master.heating.setpoint_temp","—"),
    ("fault","Ошибка котла","да/нет","slave.fault.active","I205.0"),
    ("fault_code","Код ошибки","код","slave.fault.code","I206"),
    ("diagnostic","Диагностика","да/нет","slave.diag.active","I205.6"),
    ("diagnostic_code","Код / маска диагностики","код","slave.diag.code","I229"),
    ("errors_ot","Ошибочные пакеты OT","шт.","—","I228"),
]


def iso(ms):
    return datetime.fromtimestamp(ms/1000, tz=timezone.utc).isoformat(timespec="seconds")


def csv_text(rows):
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter=";")
    writer.writerows(rows)
    return "\ufeff" + out.getvalue()


def display(v):
    if v is None:
        return "—"
    if type(v) is bool:
        return "Да" if v else "Нет"
    return str(v)


class Journal:
    def __init__(self, cfg, epoch):
        self.cfg, self.epoch = cfg, epoch
        self.latest = {}
        self.count, self.failures, self.writes = 0, 0, 0
        if cfg.db != ":memory:":
            Path(cfg.db).parent.mkdir(exist_ok=True, parents=True)
        self.db = sqlite3.connect(cfg.db, timeout=1)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS samples(session INTEGER, source TEXT, ts INTEGER, status TEXT, payload TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_samples ON samples(session,ts)")
        self.db.execute("CREATE TABLE IF NOT EXISTS events(session INTEGER, ts INTEGER, kind TEXT, message TEXT)")
        for table in ("samples","events"):
            self.db.execute(f"DELETE FROM {table} WHERE ts < ?", (epoch-7*86400000,))
        self.db.commit()

    def sample(self, ts, status, value=None):
        data = {field[0]: value[field[0]] for field in FIELDS if value and value.get(field[0]) is not None}
        with self.db:
            self.db.execute("INSERT INTO samples VALUES(?,?,?,?,?)",
                            (self.epoch, self.cfg.adapter, ts, status, json.dumps(data, ensure_ascii=False)))
        if status == "online":
            self.count += 1
            self.latest.update(data)
        else:
            self.failures += 1

    def event(self, ts, kind, message):
        with self.db:
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (self.epoch, ts, kind, message))
        if kind == "command":
            self.writes += 1

    def parameters(self):
        for key, name, unit, api, register in FIELDS:
            address = {"otgateway":api, "nevoton":register, "demo":"Модель", "none":"—"}[self.cfg.adapter]
            received = key in self.latest
            result = "Нет данных"
            if received:
                result = ("Демо" if self.cfg.adapter == "demo" else "Получено") + " · " + display(self.latest[key])
                if key == "target" and self.writes:
                    result += " · запись сверена"
            yield [address, name, "R/W" if key == "target" and self.cfg.mode in ("demo","control") else "R", unit, result]

    def export(self, kind):
        if kind == "parameters":
            return csv_text([["Адрес","Назначение","Доступ","Единицы","Результат за сеанс"], *self.parameters()])
        if kind == "events":
            rows = self.db.execute("SELECT ts,kind,message FROM events WHERE session=? ORDER BY rowid", (self.epoch,))
            return csv_text([["UTC","Источник","Тип","Событие"],
                             *[[iso(ts), self.cfg.adapter, k, msg] for ts,k,msg in rows]])
        rows = self.db.execute("SELECT ts,status,payload FROM samples WHERE session=? ORDER BY ts DESC LIMIT 86400",
                               (self.epoch,)).fetchall()
        def records():
            yield ["UTC","Источник","Связь"]+[name+" ("+unit+")" for _,name,unit,_,_ in FIELDS]
            for ts,status,payload in reversed(rows):
                data = json.loads(payload)
                yield [iso(ts), self.cfg.adapter, status]+[data.get(f[0]) for f in FIELDS]
        return csv_text(records())
