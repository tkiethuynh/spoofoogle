"""Process-scoped egress restriction: LAN and explicitly allowed API hosts only.

This does not firewall the Mini or other processes on the computer. Router or
isolated-network enforcement is still needed before claiming full isolation.
"""
import ipaddress
import logging
import socket
import sys
import threading


class EgressPolicy:
    def __init__(self, lan=None, api_host='api.deepseek.com', resolver=None, extra_api_hosts=()):
        if lan is None:
            from pathlib import Path
            from network_environment import load
            try:lan=load(Path(__file__).resolve().parent)['subnet']
            except (OSError,ValueError):lan='127.0.0.0/8'
        self.networks = tuple(ipaddress.ip_network(net) for net in
                              (lan, '127.0.0.0/8', '::1/128', 'fe80::/10', 'fc00::/7',
                               '224.0.0.251/32', 'ff02::fb/128'))
        self.api_host = api_host.lower()
        self.api_hosts = {self.api_host, *(str(host).lower() for host in extra_api_hosts)}
        self.local_names = {'localhost', socket.gethostname().lower()}
        try:
            import tomllib
            from pathlib import Path
            from urllib.parse import urlsplit
            cfg=tomllib.loads((Path.home()/'.codex/config.toml').read_text(encoding='utf-8'))
            host=urlsplit(cfg.get('mcp_servers',{}).get('home-assistant',{}).get('url','')).hostname
            if host:self.local_names.add(host.lower())
        except (OSError,ValueError):pass
        self.api_addresses = set()
        self.lock = threading.Lock()
        self.resolver = resolver or socket.getaddrinfo
        self.installed = False

    @staticmethod
    def hostname(host):
        if isinstance(host, bytes):
            host = host.decode('ascii')
        return str(host).rstrip('.').lower()

    def is_lan(self, host):
        try:
            ip = ipaddress.ip_address(self.hostname(host).split('%', 1)[0])
        except ValueError:
            return False
        return any(ip in network for network in self.networks)

    def check_dns(self, host):
        if host is None:
            return
        name = self.hostname(host)
        with self.lock:
            registered = name.split('%', 1)[0] in self.api_addresses
        if self.is_lan(name) or registered or name in self.api_hosts or name in self.local_names or name.endswith('.local'):
            return
        raise PermissionError('External DNS blocked by offline experiment: ' + name)

    def resolve(self, host, port, *args, **kwargs):
        self.check_dns(host)
        result = self.resolver(host, port, *args, **kwargs)
        name = self.hostname(host)
        with self.lock:
            registered = name.split('%', 1)[0] in self.api_addresses
        if name in self.api_hosts or registered:
            addresses = {str(ipaddress.ip_address(item[4][0].split('%', 1)[0])) for item in result}
            with self.lock:
                self.api_addresses.update(addresses)
            logging.info('[egress] allowed API resolution host=%s addresses=%s', name, sorted(addresses))
        else:
            for item in result:
                if host is None and ipaddress.ip_address(item[4][0].split('%', 1)[0]).is_unspecified:
                    continue
                if not self.is_lan(item[4][0]):
                    raise PermissionError('Local hostname resolved outside LAN: ' + name)
        return result

    def check_connect(self, address, udp=False):
        if not isinstance(address, tuple) or len(address) < 2:
            # Local Unix-domain sockets, when used on Linux, never leave the host.
            if isinstance(address, (str, bytes)):
                return
            raise PermissionError('Unsupported socket address')
        host, port = address[:2]
        if self.is_lan(host):
            return
        try:
            ip = str(ipaddress.ip_address(self.hostname(host).split('%', 1)[0]))
        except ValueError:
            raise PermissionError('Unresolved external socket destination: ' + self.hostname(host))
        with self.lock:
            allowed = ip in self.api_addresses
        if allowed and int(port) == 443 and not udp:
            return
        raise PermissionError(f'External socket blocked by offline experiment: {host}:{port}')

    def audit(self, event, args):
        if event == 'socket.getaddrinfo':
            self.check_dns(args[0])
        elif event in ('socket.gethostbyname', 'socket.gethostbyaddr'):
            self.check_dns(args[0])
        elif event == 'socket.getnameinfo':
            self.check_dns(args[0][0])
        elif event == 'socket.connect':
            self.check_connect(args[1], udp=(args[0].type & 0xf) == socket.SOCK_DGRAM)
        elif event in ('socket.sendto', 'socket.sendmsg'):
            if args[-1] is not None:
                self.check_connect(args[-1], udp=(args[0].type & 0xf) == socket.SOCK_DGRAM)

    def install(self):
        if self.installed:
            return
        socket.getaddrinfo = self.resolve
        sys.addaudithook(self.audit)
        self.installed = True
        logging.info('[egress] process policy enabled: LAN + %s:443; no external DNS except API hostname', ','.join(sorted(self.api_hosts)))
