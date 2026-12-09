"""Voice adapter to the locally authenticated Codex CLI; no DeepSeek fallback."""
import datetime
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from privacy import metric,temp_root
from agent_preferences import load as load_agent_preferences,selected_model

ROOT=Path(__file__).parent
WORKSPACE=ROOT/'voice_agent'


def executable():
    configured=os.environ.get('MINI_CODEX_EXE')
    if configured and Path(configured).is_file(): return configured
    deployment=ROOT/'deployment.json'
    if deployment.exists():
        configured=json.loads(deployment.read_text(encoding='utf-8-sig')).get('codex_executable')
        if configured and Path(configured).is_file():return configured
    for folder in ('bin','.local/bin','.npm-global/bin'):
        candidate=Path.home()/folder/'codex'
        if candidate.is_file():return str(candidate)
    found=shutil.which('codex')
    if found: return found
    releases=Path.home()/'.codex/packages/standalone/releases'
    candidates=list(releases.glob('*-x86_64-pc-windows-msvc/bin/codex.exe'))
    if candidates:
        return str(max(candidates,key=lambda p:tuple(int(n) for n in p.parents[1].name.split('-')[0].split('.'))))
    raise RuntimeError('Nie znaleziono Codex CLI; ustaw MINI_CODEX_EXE.')


def disabled_mcp_args(config_path=None):
    # An enabled=false override still creates an entry; Codex validates its
    # transport even when disabled. Do not invent entries on clean installs.
    import tomllib
    path=Path(config_path) if config_path is not None else Path.home()/'.codex/config.toml'
    try:servers=tomllib.loads(path.read_text(encoding='utf-8')).get('mcp_servers',{})
    except FileNotFoundError:return []
    args=[]
    for name in ('node_repl','cua_repl','rea'):
        if name in servers: args.extend(['-c',f'mcp_servers.{name}.enabled=false'])
    return args


def home_mcp_args(config_path=None):
    # Do not invent a transport-less MCP entry on a clean installation.
    import tomllib
    path=Path(config_path) if config_path is not None else Path.home()/'.codex/config.toml'
    try:server=tomllib.loads(path.read_text(encoding='utf-8')).get('mcp_servers',{}).get('home-assistant',{})
    except FileNotFoundError:return []
    if server.get('enabled') is False or not (server.get('url') or server.get('command')):return []
    return ['-c','mcp_servers.home-assistant.tools.ha_call_service.approval_mode="approve"','-c','mcp_servers.home-assistant.tool_timeout_sec=8']


def command(output):
    return [executable(),'exec','--json','--ephemeral','--skip-git-repo-check',
        '--sandbox','read-only','--cd',str(WORKSPACE),
        '-c','approval_policy="never"','-c','model_reasoning_effort='+json.dumps(load_agent_preferences(ROOT)['reasoning_effort']),
        '-c','web_search="live"',
        *(['--model',selected_model()] if selected_model() else []),
        *disabled_mcp_args(),*home_mcp_args(),
        '--output-last-message',str(output),'-']


from voice_agent_budget import bounded_voice_answer

@bounded_voice_answer
def answer(question,history=None):
    started=time.monotonic()
    if not isinstance(question,str) or not question.strip():
        raise ValueError('Expected nonempty question')
    previous=[]
    if history is not None and (not isinstance(history,(list,tuple)) or len(history)%2):
        raise ValueError('History must contain complete user/assistant pairs')
    for index,item in enumerate(history or []):
        expected='user' if index%2==0 else 'assistant'
        if not isinstance(item,dict) or item.get('role')!=expected or not isinstance(item.get('content'),str):
            raise ValueError('Invalid conversation history')
        previous.append({'role':item['role'],'content':item['content']})
    from ha_entity_catalog import context,refresh_in_background,prefetch_states
    refresh_in_background()
    fresh_states=prefetch_states(question)
    from agent_context import effective
    effective_context=effective(ROOT)
    voice_device=effective_context['current_voice_device']
    prompt=json.dumps({'local_time':datetime.datetime.now().astimezone().isoformat(),
        'known_entity_identities_not_live_states':context(question),
        'fresh_ha_read_from_this_turn':fresh_states,
        'current_voice_device':voice_device,
        'configured_context':effective_context['configured_context'],
        'voice_preferences':load_agent_preferences(ROOT),
        'speech_language':effective_context['speech_language'],
        'conversation_history':previous[-8:],'current_user_request':question},ensure_ascii=False)
    from codex_session import get_session
    if os.environ.get('MINI_CODEX_TRANSPORT','app-server')=='app-server':
        session=get_session()
        from voice_agent_budget import attach_session
        attach_session(session)
        try:
            response,tools=session.answer(prompt)
        except Exception:
            session.close()  # Never attach a later command to a failed/in-flight turn.
            raise
        if not response or len(response)>12000: raise RuntimeError('Invalid Codex answer')
        metric(ROOT,'codex',{
            'backend':'codex','transport':'persistent_app_server',
            'elapsed_seconds':round(time.monotonic()-started,3),'answer_chars':len(response),
            'tools':tools,'fresh_ha_read':fresh_states is not None,
            'ha_read_seconds':fresh_states.get('elapsed_seconds') if fresh_states else None,
            'success':True})
        return response
    environment=os.environ.copy()
    environment.pop('DEEPSEEK_API_KEY',None)
    environment.pop('OPENAI_API_KEY',None)
    environment.pop('CODEX_ACCESS_TOKEN',None)
    with tempfile.TemporaryDirectory(prefix='mini-codex-',dir=temp_root(ROOT)) as directory:
        output=Path(directory)/'answer.txt'
        process=subprocess.Popen(command(output),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,env=environment,cwd=WORKSPACE,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            stdout,stderr=process.communicate(prompt.encode('utf-8'),timeout=18)
        except subprocess.TimeoutExpired:
            if os.name=='nt':
                subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],capture_output=True)
            process.kill()
            process.communicate()
            raise RuntimeError('Agent Codex przekroczyl limit odpowiedzi; sprawdz wykonanie przed ponowieniem polecenia.') from None
        if process.returncode or not output.is_file():
            # CLI output can include tool inputs and credentials. Do not expose it.
            logging.error('[codex-agent] failed exit=%s stdout_bytes=%s stderr_bytes=%s',
                process.returncode,len(stdout),len(stderr))
            raise RuntimeError('Agent Codex nie zakonczyl odpowiedzi poprawnie.')
        response=output.read_text(encoding='utf-8').strip()
        if not response or len(response)>12000:
            raise RuntimeError('Nieprawidlowa odpowiedz agenta Codex.')
        logging.info('[codex-agent] completed answer_chars=%s',len(response))
        tools=[]
        for line in stdout.decode('utf-8',errors='replace').splitlines():
            try:
                event=json.loads(line)
            except ValueError:
                continue
            if event.get('type')=='item.completed':
                item=event.get('item',{})
                if item.get('type') in ('mcp_tool_call','web_search'):
                    tools.append({key:item[key] for key in ('type','server','tool','status') if key in item})
        metric(ROOT,'codex',{
            'backend':'codex','elapsed_seconds':round(time.monotonic()-started,3),
            'answer_chars':len(response),'tools':tools,
            'fresh_ha_read':fresh_states is not None,
            'ha_read_seconds':fresh_states.get('elapsed_seconds') if fresh_states else None,
            'success':True})
        return response


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('question')
    print(answer(parser.parse_args().question))
