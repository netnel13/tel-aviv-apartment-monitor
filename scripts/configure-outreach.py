#!/usr/bin/env python3
"""Create only the isolated Hermes agent configuration; no login or sending."""
import json
from pathlib import Path
import sys

BASE=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(BASE))
from apartment_monitor.outreach import root

home=root()/'hermes-home';home.mkdir(parents=True,exist_ok=True,mode=0o700)
config={
    'model':{'provider':'openai-codex','default':'gpt-6-luna'},
    'agent':{'reasoning_effort':'high','max_turns':6},
    'curator':{'enabled':False},
    'platform_toolsets':{'cli':['apartment_outreach']},
    'mcp_servers':{'apartment_outreach':{
        'command':str(BASE/'.venv/bin/python'),
        'args':['-m','apartment_monitor.outreach_mcp'],
        'env':{'PYTHONPATH':str(BASE)},
        'tools':{'include':['get_test_conversation','propose_message']}}}}
p=home/'config.yaml';p.write_text(json.dumps(config,indent=2));p.chmod(0o600)
(home/'SOUL.md').write_text((BASE/'prompts/outreach_agent.md').read_text())
print('Configured private draft-only Hermes profile:',home)
