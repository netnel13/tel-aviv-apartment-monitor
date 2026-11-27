#!/usr/bin/env python3
"""Generate a copy-only inquiry using the review Codex CLI configuration."""
import json
from pathlib import Path
import sys

BASE=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(BASE))
from apartment_monitor import outreach
from apartment_monitor.cli import setup_env
from apartment_monitor.inquiries import generate_inquiry


def main():
    setup_env()
    if len(sys.argv)!=2:raise SystemExit('Usage: python scripts/draft-outreach.py CONVERSATION_ID')
    with outreach.connect() as db:
        context=json.loads(outreach.conversation(db,sys.argv[1])['context'])
    if context.get('mode')!='copy':raise SystemExit('Only copy-only inquiry contexts are supported')
    message=generate_inquiry(context)
    with outreach.connect() as db:identifier=outreach.propose(db,sys.argv[1],message)
    print(identifier)
    print(message)

if __name__=='__main__':main()
