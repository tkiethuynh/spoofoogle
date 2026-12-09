"""Persistent local Codex app-server over private stdio. No public listener."""
from agent_preferences import load as load_agent_preferences,selected_model
import atexit
import json
import os
import queue
import subprocess
import threading
import time


class Session:
    def __init__(self):
        from codex_backend import executable,WORKSPACE,disabled_mcp_args,home_mcp_args
        self.workspace=WORKSPACE
        self.messages=queue.Queue()
        self.write_lock=threading.Lock()
        self.turn_lock=threading.Lock()
        self.serial=0
        self.thread_id=None
        self.last_turn=0
        self.pending=[]
        self.process=subprocess.Popen([executable(),'app-server','--stdio',
            '-c','approval_policy="never"','-c','model_reasoning_effort="low"',
            '-c','web_search="live"',*disabled_mcp_args(),
            *home_mcp_args()],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            cwd=WORKSPACE,env={k:v for k,v in os.environ.items() if k not in ('OPENAI_API_KEY','DEEPSEEK_API_KEY','CODEX_ACCESS_TOKEN')},creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        def read():
            try:
                for line in self.process.stdout:
                    if len(line)>8_000_000: continue
                    try: message=json.loads(line)
                    except ValueError: continue
                    if 'id' in message and 'method' in message:
                        # Never approve filesystem, shell or arbitrary permission requests.
                        self.send({'id':message['id'],'error':{'code':-32000,
                            'message':'Interactive approval unavailable in voice adapter'}})
                    else: self.messages.put(message)
            finally:
                self.messages.put({'transport_closed':True})
        threading.Thread(target=read,name='codex-session-reader',daemon=True).start()
        try:
            self.rpc('initialize',{'clientInfo':{'name':'mini_voice_agent','title':'Mini Voice Agent','version':'1'}})
            self.send({'method':'initialized','params':{}})
            self.new_thread()
            self.answer('Session warmup, not a user request. Reply only: ready.')
        except Exception:
            self.close()
            raise

    def send(self,message):
        with self.write_lock:
            self.process.stdin.write(json.dumps(message,ensure_ascii=False).encode('utf-8')+b'\n')
            self.process.stdin.flush()

    def next_message(self,deadline):
        try: message=self.messages.get(timeout=max(0.01,deadline-time.monotonic()))
        except queue.Empty: raise TimeoutError('Codex session timeout') from None
        if message.get('transport_closed'): raise RuntimeError('Codex session closed')
        return message

    def rpc(self,method,params,timeout=30):
        self.serial+=1
        request_id=self.serial
        self.send({'id':request_id,'method':method,'params':params})
        deadline=time.monotonic()+timeout
        while True:
            message=self.next_message(deadline)
            if message.get('id')==request_id:
                if 'error' in message:
                    raise RuntimeError('Codex protocol request rejected: '+method)
                return message.get('result',{})
            self.pending.append(message)

    def new_thread(self):
        from agent_context import effective
        instructions=lambda root:effective(root)['system_instructions']
        self.current_instructions=instructions(self.workspace.parent)
        self.current_model=selected_model()
        result=self.rpc('thread/start',{'cwd':str(self.workspace),'ephemeral':True,
            'sandbox':'workspace-write','approvalPolicy':'never',
            'developerInstructions':self.current_instructions,'model':self.current_model})
        self.thread_id=result['thread']['id']
        self.last_turn=time.monotonic()
        self.pending.clear()

    def answer(self,prompt):
        with self.turn_lock:
            if getattr(self,'workspace',None) is not None:
                from agent_context import effective
                instructions=lambda root:effective(root)['system_instructions']
                if instructions(self.workspace.parent)!=getattr(self,'current_instructions',None) or selected_model()!=getattr(self,'current_model',None):self.reset_on_next_turn=True
            if getattr(self,'reset_on_next_turn',False) or time.monotonic()-self.last_turn>300:
                self.new_thread()
                self.reset_on_next_turn=False
            self.pending.clear()
            result=self.rpc('turn/start',{'threadId':self.thread_id,'input':[
                {'type':'text','text':prompt}],'effort':load_agent_preferences()['reasoning_effort']},timeout=30)
            turn_id=result['turn']['id']
            deadline=time.monotonic()+18
            responses=[]
            tools=[]
            tool_started={}
            while True:
                if time.monotonic()>=deadline:raise TimeoutError('Codex voice turn exceeded deadline')
                message=self.pending.pop(0) if self.pending else self.next_message(deadline)
                params=message.get('params',{})
                if params.get('threadId')!=self.thread_id: continue
                if message.get('method')=='item/started':
                    item=params.get('item',{})
                    if item.get('type') in ('mcpToolCall','webSearch'):tool_started[item.get('id')]=time.monotonic()
                if message.get('method')=='item/completed':
                    item=params.get('item',{})
                    if item.get('type')=='agentMessage' and item.get('phase')!='commentary':
                        responses.append(item.get('text',''))
                    if item.get('type') in ('mcpToolCall','webSearch'):
                        tools.append({key:item[key] for key in ('type','server','tool','status') if key in item})
                        if item.get('id') in tool_started:tools[-1]['elapsed_seconds']=round(time.monotonic()-tool_started[item.get('id')],3)
                if message.get('method')=='turn/completed' and params.get('turn',{}).get('id')==turn_id:
                    if params['turn'].get('status')!='completed':
                        raise RuntimeError('Codex turn failed; verify actions before retrying')
                    break
            self.last_turn=time.monotonic()
            response='\n'.join(responses).strip()
            if not response: raise RuntimeError('Codex returned no final answer')
            return response,tools

    def close(self):
        if self.process.poll() is not None: return
        try:
            self.process.stdin.close()
            self.process.wait(timeout=3)
        except (OSError,subprocess.TimeoutExpired):
            if os.name=='nt':
                subprocess.run(['taskkill','/PID',str(self.process.pid),'/T','/F'],capture_output=True)
            self.process.kill()


_session=None
_login_generation=None
_lock=threading.Lock()


def get_session():
    global _session,_login_generation
    from codex_auth import generation
    from codex_backend import ROOT
    with _lock:
        current=generation(ROOT)
        if _session is None or _session.process.poll() is not None or current!=_login_generation:
            if _session is not None:_session.close()
            _session=Session();_login_generation=current
        return _session


def warm():
    def start():
        try: get_session()
        except Exception: pass
    threading.Thread(target=start,name='codex-prewarm',daemon=True).start()


def close():
    if _session is not None: _session.close()


atexit.register(close)


def clear_context():
    # Do not create a session or wait for background warmup to stop a conversation.
    if _session is not None:_session.reset_on_next_turn=True
