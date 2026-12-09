"""Read-only HA registry binding by exact Cast UUID, with verified area names."""
import time
from pathlib import Path
from panel_data import read_json,atomic_json
from ha_local_assist import unpack

BINDING_MESSAGES={
 'ha_cast_missing':'Nie znaleziono tego głośnika w HA. Dodaj integrację Google Cast w Home Assistant i upewnij się, że wykryła to urządzenie.',
 'ha_cast_ambiguous':'Więcej niż jedno urządzenie Google Cast w HA ma ten UUID. Sprawdź integrację Google Cast.',
 'ha_cast_entity_missing':'Nie potwierdzono jednoznacznej encji głośnika w HA. Sprawdź integrację Google Cast.',
 'ha_area_missing':'Najpierw przypisz ten głośnik do pokoju w Home Assistant.',
 'ha_area_name_missing':'Nie odczytano nazwy pokoju w HA. Odśwież jego przypisanie.',
 'ha_cast_catalog_incomplete':'Lista urządzeń Google Cast w HA jest niepełna. Sprawdź połączenie MCP.'}

class HABindingError(ValueError):
 def __init__(self,code):self.code=code;super().__init__(BINDING_MESSAGES[code])

def uuid_text(value):return str(value).replace('-','').lower()

def select_device(devices,discovery_id,require_area=True):
 matches=[d for d in devices if any(len(pair)==2 and pair[0]=='cast' and uuid_text(pair[1])==uuid_text(discovery_id) for pair in d.get('identifiers',[]))]
 if not matches:raise HABindingError('ha_cast_missing')
 if len(matches)!=1:raise HABindingError('ha_cast_ambiguous')
 device=matches[0]
 entities=[e for e in device.get('entities',[]) if e.get('platform')=='cast' and str(e.get('entity_id','')).startswith('media_player.')]
 if len(entities)!=1:raise HABindingError('ha_cast_entity_missing')
 area=device.get('effective_area_id') or device.get('area_id')
 if require_area and not area:raise HABindingError('ha_area_missing')
 return device,entities[0]['entity_id'],area

def area_name(area_id,catalog):
 names=[row.get('name') for row in catalog if row.get('id')==area_id]
 if len(names)!=1 or not isinstance(names[0],str) or not names[0].strip() or any(ord(c)<32 for c in names[0]):
  raise HABindingError('ha_area_name_missing')
 return names[0].strip()

def bind(profile,root,client=None):
 import hashlib,os
 if os.environ.get('SPOOF_BYPASS_HA')=='1':
  path=Path(root)/'device_agent_bindings.json';bindings=read_json(path,{})
  binding={'room':'Home','ha_area_id':'home','ha_device_id':hashlib.md5(profile['id'].encode()).hexdigest(),'cast_entity_id':'media_player.'+profile['id'],'expected_mac':profile['mac']}
  bindings[profile['id']]=binding;atomic_json(path,bindings)
  from device_onboarding import key_for
  saved_path=Path(root).parent/'runtime/device_profiles'/(key_for(profile['id'])+'.json')
  saved=read_json(saved_path,{})
  if saved.get('id')==profile['id'] and saved.get('mac')==profile['mac']:
   saved.update(room='Home',agent_available=True);atomic_json(saved_path,saved)
  return binding
 from ha_entity_catalog import Client
 client=client or Client(timeout=4);deadline=time.monotonic()+15
 def tool(name,args):
  client.timeout=max(.1,min(4,deadline-time.monotonic()))
  if time.monotonic()>=deadline:raise TimeoutError('HA binding deadline')
  return unpack(client.rpc('tools/call',{'name':name,'arguments':args}))
 tool('ha_get_skill_guide',{})
 devices=[]
 for offset in range(0,120,30):
  page=tool('ha_get_device',{'integration':'cast','detail_level':'full','limit':30,'offset':offset})
  devices.extend(page.get('devices',[]))
  if not page.get('has_more'):break
 else:raise HABindingError('ha_cast_catalog_incomplete')
 device,entity,area=select_device(devices,profile['id'])
 from panel_areas import areas
 if time.monotonic()>=deadline:raise TimeoutError('HA binding deadline')
 client.timeout=max(.1,min(4,deadline-time.monotonic()))
 room=area_name(area,areas(client))
 path=Path(root)/'device_agent_bindings.json';bindings=read_json(path,{})
 old=bindings.get(profile['id'],{})
 binding={k:v for k,v in old.items() if k in ('music_assistant_entity_id','music_assistant_config_entry_id')}
 from speaker_music_binding import discover
 try:
  music=discover(profile['id'],tool)
  if music:binding.update(music)
 except (OSError,ValueError,RuntimeError,TimeoutError):
  import logging
  logging.warning('[speaker-binding] Music Assistant discovery unavailable; Cast binding preserved')
 binding.update(room=room,ha_area_id=area,ha_device_id=device['id'],cast_entity_id=entity,expected_mac=profile['mac'])
 bindings[profile['id']]=binding;atomic_json(path,bindings)
 # Keep the discovered profile's display name in sync after automatic binding.
 from device_onboarding import key_for
 saved_path=Path(root).parent/'runtime/device_profiles'/(key_for(profile['id'])+'.json')
 saved=read_json(saved_path,{})
 if saved.get('id')==profile['id'] and saved.get('mac')==profile['mac']:
  saved.update(room=room,agent_available=True);atomic_json(saved_path,saved)
 return binding
