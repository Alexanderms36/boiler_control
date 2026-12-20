"""Read-only ESP32 compatibility probe, usable before attaching the boiler."""
from .otgateway import OTGateway, obj
from .devices import DeviceError, numeric


async def check(cfg):
    device = OTGateway(cfg)
    try:
        await device.profile(full=True)
        print("Метрические единицы. Распознаны датчики:", ", ".join(x[0] for x in device.selected.values()))
        ot = await device.request("settings/opentherm")
        pins = [numeric(ot.get(k), 0, 254) for k in ("in_gpio","out_gpio")]
        print("Вход и выход ESP32:", *pins, " — сверить со схемой конкретного шилда.")
        ch = await device.request("settings/heating")
        print("Мин., макс. и цель отопления:", *(numeric(ch.get(k)) for k in ("min_temp","max_temp","target")))
        pid = await device.request("settings/pid")
        eq = await device.request("settings/equitherm")
        status = await device.request("vars")
        smart = obj(obj(status.get("master")).get("heating")).get("smart_control")
        direct = all(x is False for x in (smart, pid.get("enabled"), eq.get("enabled"), obj(ot.get("options")).get("native_otc")))
        print("Прямое управление по воде:", "да" if direct else "не подтверждено")
        print("Ответ OpenTherm:", "есть" if obj(status.get("slave")).get("connected") is True
              else "нет подтверждения. До подключения котла это ожидаемо.")
        print("Проверены только данные API. Проводку и готовность к пуску проверяет мастер.")
        return 0 if direct and None not in pins and pins[0] != pins[1] else 2
    except DeviceError as exc:
        print(str(exc))
        return 1
    finally:
        await device.close()
