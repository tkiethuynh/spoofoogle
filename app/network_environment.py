"""Validated deployment network, shared by discovery, HTTP and speaker workers."""
import ipaddress,json,re,socket,subprocess
from pathlib import Path
PRIVATE=tuple(ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))
REQUIRED={'interface','local_ip','router_ip','router_mac'}
OPTIONAL={'subnet','mini_ip','mini_mac','panel_hosts'}

def mac(value):
 if not isinstance(value,str) or not re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}',value) or int(value[:2],16)&1 or value=='00:00:00:00:00:00':raise ValueError('Nieprawidłowy adres MAC.')
 return value

def normalize(value,require_legacy=False):
 if not isinstance(value,dict) or not REQUIRED<=set(value) or set(value)-REQUIRED-OPTIONAL:raise ValueError('Nieprawidłowa konfiguracja sieci.')
 c=dict(value)
 if not isinstance(c['interface'],str) or not re.fullmatch('[A-Za-z0-9_.-]{1,32}',c['interface']):raise ValueError('Nieprawidłowy interfejs sieciowy.')
 host=ipaddress.IPv4Address(c['local_ip']);router=ipaddress.IPv4Address(c['router_ip'])
 # Compatibility with the old six-field /24 schema only. New installations store the detected prefix explicitly.
 if 'subnet' not in c:
  if not {'mini_ip','mini_mac'}<=set(c):raise ValueError('Wybierz podsieć w konfiguracji środowiska.')
  c['subnet']=str(ipaddress.ip_network(str(host)+'/24',strict=False))
 subnet=ipaddress.IPv4Network(c['subnet'],strict=True)
 if not any(subnet.subnet_of(n) for n in PRIVATE) or not 8<=subnet.prefixlen<=30:raise ValueError('Wymagana prywatna podsieć IPv4 LAN.')
 for address in (host,router):
  if address not in subnet or address in (subnet.network_address,subnet.broadcast_address):raise ValueError('Adres poza skonfigurowaną podsiecią.')
 if host==router:raise ValueError('Adres serwera jest adresem routera.')
 c['router_mac']=mac(c['router_mac'].lower() if isinstance(c['router_mac'],str) else c['router_mac'])
 if ('mini_ip' in c)!=('mini_mac' in c):raise ValueError('Niepełny profil zgodności głośnika.')
 if 'mini_ip' in c:
  device=ipaddress.IPv4Address(c['mini_ip'])
  if device not in subnet or device in (host,router,subnet.network_address,subnet.broadcast_address):raise ValueError('Nieprawidłowy adres starszego profilu głośnika.')
  c['mini_mac']=mac(c['mini_mac'].lower() if isinstance(c['mini_mac'],str) else c['mini_mac'])
  if c['mini_mac']==c['router_mac']:raise ValueError('Kolizja adresów MAC.')
 elif require_legacy:raise ValueError('Brak profilu zgodności. Dodaj głośnik przez panel.')
 names=c.get('panel_hosts',[])
 if not isinstance(names,list) or len(names)>10 or any(not isinstance(n,str) or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9.-]{0,252}',n) for n in names):raise ValueError('Nieprawidłowa nazwa panelu.')
 if 'panel_hosts' in c:c['panel_hosts']=list(dict.fromkeys(n.lower() for n in names))
 return c

def load(root,require_legacy=False):
 path=Path(root)/'linux_network.json'
 if not path.exists():raise ValueError('Najpierw skonfiguruj środowisko sieciowe w panelu.')
 return normalize(json.loads(path.read_text(encoding='utf-8-sig')),require_legacy)

def valid_device(address,c,exclude_legacy=True):
 c=normalize(c);ip=ipaddress.IPv4Address(address);subnet=ipaddress.IPv4Network(c['subnet'])
 excluded={c['local_ip'],c['router_ip'],str(subnet.network_address),str(subnet.broadcast_address)}
 if exclude_legacy and c.get('mini_ip'):excluded.add(c['mini_ip'])
 if ip not in subnet or str(ip) in excluded:raise ValueError('Adres głośnika nie należy do wybranej sieci lub jest zarezerwowany.')
 return str(ip)

def neighbor(address,c):
 valid_device(address,c,exclude_legacy=False)
 result=subprocess.run(['ip','-j','neigh','show','to',address,'dev',c['interface']],capture_output=True,text=True,timeout=3,check=True)
 entries=json.loads(result.stdout);values={e.get('lladdr','').lower() for e in entries if e.get('dst')==address and e.get('dev',c['interface'])==c['interface']}
 if len(values)!=1:raise ValueError('Nie potwierdzono adresu MAC na wybranym interfejsie.')
 return mac(values.pop())

def detect(interface=None):
 routes=json.loads(subprocess.check_output(['ip','-j','-4','route','show','default'],text=True,timeout=4))
 candidates=[route for route in routes if route.get('gateway') and route.get('dev') and (interface is None or route['dev']==interface)]
 if not candidates:raise ValueError('Nie znaleziono trasy domyślnej. Wybierz interfejs ręcznie.')
 best=min(r.get('metric',0) for r in candidates);candidates=[r for r in candidates if r.get('metric',0)==best]
 if len({(r['dev'],r['gateway']) for r in candidates})!=1:raise ValueError('Niejednoznaczna trasa domyślna. Wybierz interfejs.')
 route=candidates[0];rows=json.loads(subprocess.check_output(['ip','-j','-4','addr','show','dev',route['dev']],text=True,timeout=4))
 addresses=[a for row in rows for a in row.get('addr_info',[]) if a.get('family')=='inet' and any(ipaddress.ip_address(a['local']) in n for n in PRIVATE)]
 if route.get('prefsrc'):addresses=[a for a in addresses if a['local']==route['prefsrc']]
 addresses=[a for a in addresses if ipaddress.ip_address(route['gateway']) in ipaddress.ip_network(a['local']+'/'+str(a['prefixlen']),strict=False)]
 if len(addresses)!=1:raise ValueError('Wybierz jednoznaczny adres LAN na interfejsie.')
 a=addresses[0];c={'interface':route['dev'],'local_ip':a['local'],'subnet':str(ipaddress.ip_network(a['local']+'/'+str(a['prefixlen']),strict=False)),'router_ip':route['gateway']}
 entries=json.loads(subprocess.check_output(['ip','-j','neigh','show','to',c['router_ip'],'dev',c['interface']],text=True,timeout=4))
 values={e.get('lladdr','').lower() for e in entries if e.get('dst')==c['router_ip'] and e.get('dev',c['interface'])==c['interface'] and e.get('lladdr')}
 if len(values)!=1:raise ValueError('Nie odczytano MAC routera. Uzupełnij go w konfiguracji.')
 c['router_mac']=mac(values.pop());return normalize(c)

def panel_access(peer,host,root):
 ip=ipaddress.ip_address(peer)
 try:c=load(root)
 except (OSError,ValueError):c=None
 ts=ipaddress.ip_network('100.64.0.0/10')
 if not ip.is_loopback and ip not in ts and (c is None or ip not in ipaddress.ip_network(c['subnet'])):return False
 names={'localhost','127.0.0.1','::1','100.87.139.99',socket.gethostname(),socket.gethostname()+'.local'}
 if c:names|={c['local_ip'],*c.get('panel_hosts',[])}
 return host in names


def resolve_peer(c,address):
 """Explicit L2 identity query on the configured LAN; requires the worker's raw-socket capability."""
 from scapy.all import Ether,ARP,srp,get_if_hwaddr
 ip=ipaddress.IPv4Address(address);subnet=ipaddress.ip_network(c['subnet'])
 if ip not in subnet or ip in (subnet.network_address,subnet.broadcast_address) or str(ip)==c['local_ip']:raise ValueError('Unsafe peer address')
 source_mac=get_if_hwaddr(c['interface'])
 answered,_=srp(Ether(src=source_mac,dst='ff:ff:ff:ff:ff:ff')/ARP(psrc=c['local_ip'],hwsrc=source_mac,pdst=str(ip)),iface=c['interface'],timeout=2,retry=0,verbose=False)
 values={str(reply.hwsrc).lower() for _,reply in answered if reply.psrc==str(ip)}
 if len(values)!=1:raise ValueError('LAN peer identity could not be resolved')
 return mac(values.pop())

def verify_peer(c,address,expected):
 if resolve_peer(c,address)!=expected:raise ValueError('Peer identity differs on selected interface; network untouched')

def verify_router(c):verify_peer(c,c['router_ip'],c['router_mac'])


def legacy_enabled(root):
 path=Path(root)/'deployment.json'
 value=json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
 return value.get('legacy_primary',True) is not False and value.get('legacy_primary_enabled',True) is not False
