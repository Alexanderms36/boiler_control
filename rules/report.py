from jinja2 import Environment, FileSystemLoader, select_autoescape
from config import ROOT
from .controller import now
from .journal import iso


def make_report(controller):
    c = controller
    templates = Environment(loader=FileSystemLoader(ROOT / "web"), autoescape=select_autoescape())
    source, bus, gateway = {
        "none": ("Оборудование не настроено", "нет обмена", "нет устройства"),
        "demo": ("Симулятор Python", "в памяти", "модель котла"),
        "otgateway": ("ESP32-C6 и OpenTherm Shield", "Wi-Fi, HTTP REST", "OTGateway 2.x → OpenTherm → BAXI"),
        "nevoton": ("ПК и интерфейс RS-485", "Modbus RTU", "BCG-1.0.4-W → OpenTherm → BAXI"),
    }[c.cfg.adapter]
    events = c.store.db.execute("SELECT ts,kind,message FROM events WHERE session=? ORDER BY rowid", (c.epoch,)).fetchall()
    changes = sum(k == "burner" for _,k,_ in events)
    restored = sum(k=="online" and msg=="Связь восстановлена" for _,k,msg in events)
    return templates.get_template("report.html").render(
        source=source, bus=bus, gateway=gateway, cfg=c.cfg, start=iso(c.epoch), end=iso(now()),
        history=c.store, params=list(c.store.parameters()), changes=changes, restored=restored,
        fault=c.disk_error, events=[(iso(t)[11:19], message) for t,_,message in events[-5:]])
