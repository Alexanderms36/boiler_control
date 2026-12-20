"""NEVOTON BCG-1.0.4-W v1.0. Addresses are raw PDU offsets, not 4xxxx labels."""
from .devices import DeviceError, numeric


class Nevoton:
    def __init__(self, cfg, client=None):
        self.cfg = cfg
        if client is None:
            from pymodbus.client import AsyncModbusSerialClient
            client = AsyncModbusSerialClient(cfg.port, baudrate=cfg.baud, bytesize=8,
                parity=cfg.parity, stopbits=1, timeout=0.8, retries=0, reconnect_delay=0)
        self.client = client

    async def close(self):
        self.client.close()

    async def _read(self, function, addr, count):
        response = await function(addr, count=count, device_id=self.cfg.address)
        data = getattr(response, "registers", None)
        if (response.isError() or not isinstance(data, list) or len(data) != count or
                not all(type(v) is int and 0 <= v <= 65535 for v in data)):
            raise DeviceError("rtu", "Некорректный ответ Modbus. Проверьте адрес и карту регистров.")
        return dict(enumerate(data, addr))

    async def read(self, preflight=False):
        try:
            if not self.client.connected and not await self.client.connect():
                raise DeviceError("rtu", "Нет связи по RS-485. Проверьте порт и питание шлюза.")
            # Two blocks, FC03 and FC04. No configuration writes at startup.
            h = await self._read(self.client.read_holding_registers, 203, 13)
            i = await self._read(self.client.read_input_registers, 205, 25)
        except Exception as exc:
            self.client.close()
            if isinstance(exc, DeviceError):
                raise
            raise DeviceError("rtu", "Шлюз не ответил по Modbus RTU.") from exc
        if i[217] != 0:
            raise DeviceError("ot", "NEVOTON доступен, связь шлюза с котлом не подтверждена.")
        flags = i[205]
        if flags == 65535 or i[207] > 120 or h[207] not in (0, 1, 2):
            raise DeviceError("api", "Недостоверные показания NEVOTON.")
        heating, dhw, flame = (bool(flags & (1 << bit)) for bit in (1, 2, 3))
        target = numeric(h[203], 0, 80) if h[207] == 0 else None
        mode = {0:"Ожидание", 1:"Зима", 2:"Лето", 3:"Только отопление"}.get(h[212])
        fault, diag = bool(flags & 1), bool(flags & 64)
        available = i[219] == 1
        block = ""
        if fault or diag or i[229] & 0x3D or i[206] != 0:
            block = "Ошибка или диагностический флаг NEVOTON. Проверьте котёл."
        elif target is None:
            block = "Не подтверждено управление по воде (Holding 207 = 0)."
        elif h[212] not in (1, 3) or not flags & 0x100 or dhw:
            block = "Режим контура сейчас не допускает изменения цели."
        elif not (0 <= h[214] < h[215] <= 110 and 0 <= i[215] < i[214] <= 110):
            block = "Границы температуры не подтверждены шлюзом и котлом."
        # Unknown optional measurements may be zero-filled or 0xffff. A zero
        # modulation level during firing is valid and must not hide a flame.
        return dict(temp=i[207], target=target, flame=flame, block=block,
                    min=max(h[214], i[215]), max=min(h[215], i[214], 80),
                    heating=heating, dhw=dhw, operation=mode, heating_request=bool(flags & 256),
                    dhw_request=bool(flags & 512), fault=fault, fault_code=i[206], diagnostic=diag,
                    diagnostic_code=numeric(i[229], 0, 255), modulation=numeric(i[209], 0, 100),
                    pressure=numeric(i[210]/10, 0.1, 30), outside=numeric(i[211]/10-100, -80, 90),
                    return_temp=numeric(i[216], 1, 120), dhw_temp=numeric(i[208], 1, 120) if available else None,
                    exhaust=numeric(i[224], 1, 1000), tank=numeric(i[220], 1, 120),
                    errors_ot=numeric(i[228], 0, 65534))

    async def set_target(self, value):
        if not self.cfg.control or type(value) is not int or not self.cfg.low <= value <= self.cfg.high:
            raise DeviceError("denied", "Запись не разрешена.")
        # FC06 exactly once. Confirm echo, then check independent FC03 readback.
        echo = await self.client.write_register(203, value, device_id=self.cfg.address)
        if echo.isError() or getattr(echo, "address", None) != 203 or echo.registers != [value]:
            raise DeviceError("verify", "Неверное подтверждение FC06.")
        if (await self._read(self.client.read_holding_registers, 203, 1))[203] != value:
            raise DeviceError("verify", "Повторное чтение Holding 203 не совпало.")
