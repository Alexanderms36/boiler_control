"""Interactive launcher. Credentials live in the process only."""
import argparse
import getpass
import os
import ipaddress
import threading
import webbrowser
import uvicorn
from config import Settings


def main():
    parser = argparse.ArgumentParser(description="Boiler Control")
    parser.add_argument("profile", choices=["demo","check","monitor","control","none"], nargs="?", default="demo")
    parser.add_argument("--adapter", choices=["otgateway","nevoton"], default="otgateway")
    parser.add_argument("--lan", help="IPv4 этого ПК в доверенной сети. Для клиентов сети доступно только чтение.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--open", action="store_true", help="Открыть панель в браузере.")
    args = parser.parse_args()
    if args.profile == "check":
        if args.adapter != "otgateway":
            parser.error("Проверка без котла доступна только для OTGateway.")
    env = os.environ.copy()
    env["BOILER_ADAPTER"] = args.profile if args.profile in ("demo","none") else args.adapter
    env["BOILER_WRITE"] = ""
    env["BOILER_LAN_IP"] = args.lan or ""
    if env["BOILER_ADAPTER"] == "otgateway":
        env["OT_IP"] = env.get("OT_IP") or input("IPv4 ESP32: ").strip()
        env["OT_USER"] = env.get("OT_USER") or input("Логин портала: ").strip()
        env["OT_PASSWORD"] = env.get("OT_PASSWORD") or getpass.getpass("Пароль портала: ")
    elif env["BOILER_ADAPTER"] == "nevoton":
        env["RTU_PORT"] = env.get("RTU_PORT") or input("Порт RS-485 (COM3, /dev/ttyUSB0 и т. п.): ").strip()
    if args.profile == "control":
        print("Управление реальным котлом. Вводите согласованные с мастером границы.")
        env["BOILER_MIN"] = input("Минимум °C: ").strip()
        env["BOILER_MAX"] = input("Максимум °C: ").strip()
        if input("Разрешить запись на этом ПК? Введите YES: ").strip() != "YES":
            raise SystemExit("Управление не включено.")
        env["BOILER_WRITE"] = "YES"
    try:
        cfg = Settings.from_env(env)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if args.profile == "check":
        import asyncio
        from rules.check import check
        raise SystemExit(asyncio.run(check(cfg)))
    # Do not pass prompted credentials to spawned processes (including the browser).
    for key in ("OT_USER", "OT_PASSWORD", "BOILER_WRITE"):
        os.environ.pop(key, None)
    os.environ["BOILER_ADAPTER"] = "none"
    from main import create_app
    if args.lan:
        print(f"Только наблюдение в доверенной сети без пароля · http://{ipaddress.IPv4Address(args.lan)}:{args.port}")
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Панель · {url}    Выход · Ctrl+C")
    if args.open:
        def launch():
            import http.client
            try:
                conn = http.client.HTTPConnection("127.0.0.1", args.port, timeout=1)
                conn.request("GET", "/api/status")
                if conn.getresponse().status == 200:
                    webbrowser.open(url)
                conn.close()
            except OSError:
                print("Введите адрес в браузере вручную.")
        opener = threading.Timer(2.0, launch)
        opener.daemon = True
        opener.start()
    uvicorn.run(create_app(cfg), host="0.0.0.0" if args.lan else "127.0.0.1",
                port=args.port, workers=1, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
