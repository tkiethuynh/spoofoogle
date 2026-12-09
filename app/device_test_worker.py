"""Owned Gen1/Gen2 worker: bounded transport test or isolated voice agent."""
import argparse,ipaddress,json,logging,os,re,signal,socket,ssl,subprocess,sys,tempfile,threading,time
from pathlib import Path
from device_onboarding import profile_path,storage,neighbor
from panel_data import atomic_json,read_json
ROOT=Path(__file__).resolve().parent
PORT=9443

def validate_profile(profile,network):
 from network_environment import valid_device
 valid_device(profile['ip'],network)
 if profile.get('model') not in ('Google Nest Mini','Google Home Mini'):raise ValueError('Unsupported device model')
 mac=profile.get('mac','')
 if not re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}',mac) or int(mac[:2],16)&1 or mac in {network.get('mini_mac'),network['router_mac']}:raise ValueError('Unsafe device identity')
 return profile

def ports_for(profile):
 if 'tls_port' in profile and 'http_port' in profile:
  ports=(profile['tls_port'],profile['http_port'])
  if any(type(p) is not int or not 1024<=p<=65535 for p in ports) or ports[0]==ports[1]:raise ValueError('Invalid allocated ports')
  return ports
 ip=ipaddress.IPv4Address(profile['ip']);suffix=ip.packed[-1]
 if not 1<=suffix<=254:raise ValueError('Unsafe device address')
 return 9400+suffix,10400+suffix

def table_for(profile):
 table=profile.get('network_table','mini_test_'+profile['ip'].split('.')[-1])
 if not re.fullmatch('mini_(?:test_[0-9]{1,3}|device_[a-f0-9]{16})',table):raise ValueError('Invalid network table')
 return table

def rules(profile,network):
 validate_profile(profile,network)
 ip=profile['ip'];table=table_for(profile)
 tls_port,http_port=ports_for(profile)
 iface=network['interface'];host=network['local_ip']
 if not re.fullmatch('[A-Za-z0-9_.-]{1,32}',iface):raise ValueError('Invalid interface')
 ipaddress.IPv4Address(host)
 return table,f"""table inet {table} {{
 set local_v4 {{ type ipv4_addr; flags interval; elements = {{ 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 127.0.0.0/8, 224.0.0.0/4, 255.255.255.255 }} }}
 chain prerouting {{ type nat hook prerouting priority -101; policy accept;
  iifname "{iface}" ip saddr {ip} ip daddr {host} tcp dport 443 counter dnat ip to {host}:{tls_port}
  iifname "{iface}" ip saddr {ip} ip daddr != @local_v4 tcp dport 443 counter dnat ip to {host}:{tls_port}
  iifname "{iface}" ip saddr {ip} ip daddr {host} tcp dport 80 counter dnat ip to {host}:{http_port}
  iifname "{iface}" ip saddr {ip} ip daddr != @local_v4 tcp dport 80 counter dnat ip to {host}:{http_port}
 }}
 chain forward {{ type filter hook forward priority -11; policy accept;
  iifname "{iface}" ip saddr {ip} ip daddr != @local_v4 counter drop
 }}
}}
""".replace('\"','"')

def restore_network(profile,network):
 validate_profile(profile,network)
 from linux_network import nft
 from scapy.all import Ether,ARP,conf,get_if_hwaddr
 table=table_for(profile)
 nft(['delete','table','inet',table],check=False)
 local_mac=get_if_hwaddr(network['interface'])
 packet=Ether(src=local_mac,dst=profile['mac'])/ARP(op=2,psrc=network['router_ip'],hwsrc=network['router_mac'],pdst=profile['ip'],hwdst=profile['mac'])
 link=conf.L2socket(iface=network['interface'])
 try:
  for _ in range(5):link.send(packet);time.sleep(.1)
 finally:link.close()

def submit_fixed_response(output,stream,wav_path):
 """Explicitly finish this one-shot conversation, including post-playback control."""
 from native_s3_speaker import send_audio
 if not callable(getattr(output,'end_conversation',None)):
  raise ValueError('Test transport cannot explicitly end conversation')
 output.end_conversation()
 return send_audio(output,stream,wav_path,text='Test głośnika działa.')

def test_completion_due(mode,deadline,now=None):
 return mode=='test' and deadline is not None and (time.monotonic() if now is None else now)>=deadline

def main():
 parser=argparse.ArgumentParser();parser.add_argument('--key',required=True);parser.add_argument('--mode',choices=('test','setup','agent'),default='test');args=parser.parse_args()
 profile=read_json(profile_path(ROOT,args.key),{})
 from linux_network import validate,nft
 network=validate(read_json(ROOT/'linux_network.json',{}));validate_profile(profile,network)
 from network_environment import verify_router,verify_peer
 verify_peer(network,profile['ip'],profile['mac']);verify_router(network)
 from privacy import log_handler,temp_root
 logging.basicConfig(level=logging.INFO,format='%(asctime)s [speaker:'+args.key+'] %(message)s',handlers=[log_handler(ROOT,'device_transport_'+args.key+'.log')])
 from egress_policy import EgressPolicy
 EgressPolicy(lan=network['subnet'],api_host='localhost',extra_api_hosts=('speech.platform.bing.com',)).install()
 stop=threading.Event();report={'mode':args.mode,'state':'preparing','started':time.time(),'tls_accepted':0,'s3_tls_accepted':0,'tls_rejected':0,'audio_requests':0,'response_submitted':0,'ipv6_blocked':False}
 report_path=storage(ROOT,'device_tests')/(args.key+'.json');lock=threading.Lock()
 def update(**values):
  with lock:report.update(values);atomic_json(report_path,report)
 def count(name):
  with lock:
   report[name]=report.get(name,0)+1;atomic_json(report_path,report)
   if name=='response_submitted':atomic_json(storage(ROOT,'device_evidence')/(args.key+'.json'),{'id':profile['id'],'mac':profile['mac'],'ip':profile['ip'],'verified_at':time.time(),'s3_tls_accepted':report.get('s3_tls_accepted',0),'response_submitted':report[name]})
 def terminate(signum,frame):stop.set();raise KeyboardInterrupt
 signal.signal(signal.SIGTERM,terminate);signal.signal(signal.SIGINT,terminate)
 contexts={};names=threading.local()
 default=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
 default.load_cert_chain(str(ROOT/'assets/certs/leaf_chain_new3.pem'),str(ROOT/'assets/certs/leaf_googleapis.key.pem'));default.set_alpn_protocols(['h2'])
 from speaker_transport_profiles import for_model
 transport_profile=for_model(profile['model'])
 hosts=transport_profile.bootstrap_hosts
 from device_bootstrap_profile import load as load_bootstrap_profile,capture_client
 bootstrap_replay=load_bootstrap_profile(profile,ROOT)
 bootstrap_capture=capture_client(profile,ROOT)
 update(generation=transport_profile.generation,transport_profile=transport_profile.name)
 default.set_alpn_protocols(list(transport_profile.alpn))
 for host in hosts+('connectivitycheck.gstatic.com',):
  chain=ROOT/('local_probe_chain.pem' if host=='connectivitycheck.gstatic.com' else 'bootstrap_'+host.replace('.','_')+'_chain.pem')
  if not chain.exists():continue
  context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(str(chain),str(ROOT/'assets/certs/leaf_googleapis.key.pem'));context.set_alpn_protocols(['h2','http/1.1']);contexts[host]=context
 def sni(sock,name,context):
  observed=name if isinstance(name,str) and re.fullmatch('[a-z0-9.-]{1,253}',name) and name.endswith(('.googleapis.com','.google.com','.gstatic.com')) else '<unsupported>'
  names.observed=observed
  update(last_clienthello={'host':observed,'supported':name in hosts+('connectivitycheck.gstatic.com','assistant-s3-pa.googleapis.com'),'at':time.time()})
  names.host=name if name in hosts+('connectivitycheck.gstatic.com','assistant-s3-pa.googleapis.com') else '<unsupported>'
  if name in contexts:sock.context=contexts[name]
 default.sni_callback=sni
 listener=socket.socket();listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);listener.bind((network['local_ip'],ports_for(profile)[0]));listener.listen(8);listener.settimeout(.5)
 table,configuration=rules(profile,network);installed=False;worker=None;agent=None;http_probe=None;finish_after=[None]
 with tempfile.TemporaryDirectory(prefix='speaker-test-',dir=temp_root(ROOT)) as temporary:
  folder=Path(temporary);text=folder/'text.txt';wav=folder/'response.wav'
  try:
   if args.mode in ('agent','setup'):
    from device_agent_bridge import Agent
    agent=Agent(profile,ROOT)
   else:
    from speech_worker import SpeechWorker
    worker=SpeechWorker();text.write_text('Test głośnika działa.',encoding='utf-8');worker.speak(text,wav)
   from connectivity_probe import start_http_probe
   http_probe=start_http_probe(bind_host=network['local_ip'],port=ports_for(profile)[1],allowed_peers=(profile['ip'],))
   from connection_admission import ConnectionAdmission
   admission=ConnectionAdmission()
   from transport_lifecycle import Connections
   connections=Connections()
   def close_transport():
    stop.set();listener.close();connections.close()
   live_ports=set();live_ports_lock=threading.Lock()
   def connection_active(port):
    with live_ports_lock:return port in live_ports
   def fixed_reply(request,output,stream,sequence):
    count('audio_requests')
    info=submit_fixed_response(output,stream,wav)
    finish_after[0]=time.monotonic()+max(4,info.get('duration',0)+1)
    update(state='testing' if args.mode=='setup' else 'finishing')
    count('response_submitted')
    count('conversation_end_requested')
    logging.info('[speaker-test] fixed reply submitted stream=%s; conversation end requested',stream)
   def agent_reply(request,output,stream,sequence,continuation=False):
    count('audio_requests')
    agent.callback(request,output,stream,sequence,continuation=continuation)
    count('response_submitted')
   def followup_reply(*args):return agent_reply(*args,continuation=True)
   def finish_test():
    while not stop.wait(.1):
     if test_completion_due(args.mode,finish_after[0]):
      os.kill(os.getpid(),signal.SIGTERM);return
   threading.Thread(target=finish_test,name='test-completion',daemon=True).start()
   def handle(connection,peer_port,handshake_lease):
    service_lease=None
    count('tcp_accepted')
    names.host='<no-clienthello>'
    try:
     connection.settimeout(4)
     with default.wrap_socket(connection,server_side=True,do_handshake_on_connect=False) as tls:
      connections.add(tls,previous=connection)
      tls.do_handshake()
      count('tls_accepted');update(last_host=names.host,last_tls_accepted={'host':names.host,'at':time.time()})
      handshake_lease.release()
      if names.host not in hosts+('connectivitycheck.gstatic.com','assistant-s3-pa.googleapis.com'):return
      kind='voice' if names.host=='assistant-s3-pa.googleapis.com' else 'connectivity' if names.host=='connectivitycheck.gstatic.com' else 'bootstrap'
      service_lease=admission.acquire(kind,host=names.host if kind=='bootstrap' else None)
      if service_lease is None:
       count(kind+'_capacity_rejected');logging.warning('[speaker-transport] speaker=%s %s_capacity_rejected',args.key,kind);return
      if names.host=='assistant-s3-pa.googleapis.com':
       count('s3_tls_accepted')
       from s3_offline import run_offline_s3
       from s3_offline import load_control_config
       run_offline_s3(tls,agent_reply if agent else fixed_reply,(ROOT/'assets/mic_flac_header.bin').read_bytes(),capture_limit=8,speech_stop=True,idle_timeout=0 if agent else 30,stop_event=stop,control_max_duration=5 if agent else .5,control_config=load_control_config() if agent else None,on_continuation=followup_reply if agent else None,arbitration_speaker=profile['key'],arbitration_enabled=bool(agent),endpoint_root=agent.app if agent else ROOT)
      elif names.host=='connectivitycheck.gstatic.com':
       from connectivity_probe import serve_connectivity
       serve_connectivity(tls)
      else:
       from bootstrap_service import serve_bootstrap_service
       serve_bootstrap_service(tls,names.host,ROOT/'bootstrap_debug',bootstrap_replay,stop_event=stop,idle_timeout=30,capture=bootstrap_capture)
    except ssl.SSLError as error:
     if stop.is_set():return
     reason=getattr(error,'reason',None) or type(error).__name__
     observed=getattr(names,'observed',names.host)
     count('tls_rejected');update(last_host=names.host,last_tls_error={'host':observed,'reason':reason,'at':time.time()})
     logging.warning('[speaker-transport] speaker=%s host=%s tls_reason=%s',args.key,observed,reason)
    except Exception as error:
     if stop.is_set():return
     if names.host=='connectivitycheck.gstatic.com':
      count('connectivity_errors');update(connectivity_last_error=type(error).__name__)
     else:
      update(error_type=type(error).__name__,last_transport_error={'host':names.host,'type':type(error).__name__,'at':time.time()})
      logging.warning('[speaker-transport] speaker=%s host=%s error_type=%s',args.key,names.host,type(error).__name__)
    finally:
     connections.discard(connection)
     if 'tls' in locals():connections.discard(tls)
     connection.close()
     with live_ports_lock:live_ports.discard(peer_port)
     handshake_lease.release()
     if service_lease is not None:service_lease.release()
   def accept():
    while not stop.is_set():
     try:connection,peer=listener.accept()
     except socket.timeout:continue
     except OSError:break
     if peer[0]!=profile['ip']:connection.close();continue
     handshake_lease=admission.acquire('handshake')
     if handshake_lease is None:
      count('connection_capacity_rejected');logging.warning('[speaker-transport] speaker=%s connection_capacity_rejected',args.key);connection.close();continue
     with live_ports_lock:live_ports.add(peer[1])
     connections.add(connection)
     threading.Thread(target=handle,args=(connection,peer[1],handshake_lease),daemon=True).start()
   threading.Thread(target=accept,daemon=True).start()
   nft(['list','table','inet',table],check=False)
   nft(['delete','table','inet',table],check=False)
   nft(['--check','--file','-'],input=configuration)
   nft(['--file','-'],input=configuration);installed=True
   update(state='active' if agent else 'testing')
   def network_health():
    while not stop.is_set():
     try:
      if args.mode=='setup' and read_json(profile_path(ROOT,args.key),{}).get('desired_mode')=='agent':update(mode='agent')
      result=nft(['-j','list','table','inet',table],check=False)
      rows=json.loads(result.stdout).get('nftables',[]) if result.returncode==0 else []
      summary=[]
      for row in rows:
       rule=row.get('rule',{})
       for expr in rule.get('expr',[]):
        if 'counter' in expr:summary.append({'chain':rule.get('chain'),'packets':expr['counter'].get('packets',0)})
      with live_ports_lock:live=len(live_ports)
      update(network_health={'table_present':result.returncode==0,'counters':summary,'live_local_connections':live,'connection_slots':admission.snapshot(),'at':time.time()})
     except Exception as error:update(network_health={'error_type':type(error).__name__,'at':time.time()})
     stop.wait(10)
   threading.Thread(target=network_health,name='speaker-network-health',daemon=True).start()
   import probe_forwarder as forwarder
   forwarder.LOCAL_CONNECTION_ACTIVE=connection_active
   forwarder.BEFORE_RESTORE=close_transport
   forwarder.IFACE=network['interface'];forwarder.PC_IP=network['local_ip'];forwarder.MINI_IP=profile['ip'];forwarder.MINI_MAC=profile['mac'];forwarder.ROUTER_IP=network['router_ip'];forwarder.ROUTER_MAC=network['router_mac']
   sys.argv=[str(ROOT/'probe_forwarder.py'),'--server-pid',str(os.getpid()),'--seconds','0' if agent or args.mode=='setup' else '180','--block-wan','--local-connectivity','--local-ntp','--observe-bootstrap','--stats-json',str(storage(ROOT,'device_tests')/(args.key+'.network.json'))]
   forwarder.main()
  except KeyboardInterrupt:pass
  except Exception as error:update(state='failed',error_type=type(error).__name__);raise
  finally:
   stop.set();listener.close()
   if 'connections' in locals():connections.close()
   if installed:nft(['delete','table','inet',table],check=False)
   if http_probe is not None:http_probe.close()
   if worker is not None:worker.close()
   if agent is not None:agent.close()
   update(state='finished' if report.get('state')!='failed' else 'failed',finished=time.time())
if __name__=='__main__':main()
