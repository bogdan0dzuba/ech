import socket
import sys
import errno

HOST = "159.194.252.11"
DOMAINS = ("echo-ai.tech", "www.echo-ai.tech", "app.echo-ai.tech", "api.echo-ai.tech")
PORTS = (22, 80, 443, 5432, 8000)

def main():
    print("| Домен | IPv4 | Совпадение |")
    print("|---|---|---|")
    for domain in DOMAINS:
        try:
            addresses = sorted({item[4][0] for item in socket.getaddrinfo(domain, None, socket.AF_INET)})
            status = "да" if addresses == [HOST] else "нет"
            print(f"| {domain} | {', '.join(addresses)} | {status} |")
        except socket.gaierror as exc:
            print(f"| {domain} | нет ответа ({exc.errno}) | нет |")
    print("\n| Порт TCP | Состояние |")
    print("|---|---|")
    unsafe = False
    for port in PORTS:
        try:
            with socket.create_connection((HOST, port), timeout=5):
                state = "открыт"
        except ConnectionRefusedError:
            state = "закрыт (отказ)"
        except TimeoutError:
            state = "недоступен (тайм-аут)"
        except OSError as exc:
            state = f"не определено ({exc.errno})"
        print(f"| {port} | {state} |")
        if port in (5432, 8000) and state not in ("закрыт (отказ)", "недоступен (тайм-аут)"):
            unsafe = True
    return int(unsafe)

if __name__ == "__main__":
    sys.exit(main())
