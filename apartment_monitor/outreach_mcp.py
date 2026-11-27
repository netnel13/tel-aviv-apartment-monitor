"""Small stdio MCP server: the model can read test context and propose drafts only.

No approval, recipient-selection, transport, shell, or general database tool is
exposed. Stdout is reserved for newline-delimited JSON-RPC frames.
"""
import json
import sys
from . import outreach

TOOLS=[
 {'name':'get_test_conversation','description':'Read the apartment context and previously proposed messages for a conversation.',
  'inputSchema':{'type':'object','properties':{'conversation_id':{'type':'string'}},'required':['conversation_id'],'additionalProperties':False}},
 {'name':'propose_message','description':'Save a Hebrew inquiry draft for owner review. This never approves or sends it. Recipient is selected by application code, not the model.',
  'inputSchema':{'type':'object','properties':{'conversation_id':{'type':'string'},'message':{'type':'string','minLength':1,'maxLength':1800}},'required':['conversation_id','message'],'additionalProperties':False}}
]


def call(name,arguments):
    expected={'conversation_id','message'} if name=='propose_message' else {'conversation_id'}
    if name not in {'get_test_conversation','propose_message'} or not isinstance(arguments,dict) or set(arguments)!=expected:
        raise ValueError('Unknown tool or arguments; no recipient/approval parameters are accepted')
    with outreach.connect() as conn:
        row=outreach.conversation(conn,arguments['conversation_id'])
        if name=='get_test_conversation':
            # No selected recipient or account credentials are exposed.
            return {'conversation_id':row['id'],'apartment':json.loads(row['context']),
                'drafts':[dict(r) for r in conn.execute('SELECT id,message,state FROM drafts WHERE conversation_id=? ORDER BY created_at',(row['id'],))]}
        identifier=outreach.propose(conn,row['id'],arguments['message'])
        return {'draft_id':identifier,'state':outreach.get_draft(conn,identifier)['state'],
                'next_step':'An owner must request/review approval in Telegram. No message has been sent.'}


def respond(request):
    method=request.get('method')
    if method=='initialize':
        return {'protocolVersion':'2024-11-05','capabilities':{'tools':{}},'serverInfo':{'name':'apartment-outreach-test','version':'0.1.0'}}
    if method=='ping':return {}
    if method=='tools/list':return {'tools':TOOLS}
    if method=='tools/call':
        try:
            result=call(request.get('params',{}).get('name'),request.get('params',{}).get('arguments',{}))
            return {'content':[{'type':'text','text':json.dumps(result,ensure_ascii=False)}]}
        except (ValueError,TypeError,KeyError) as exc:
            return {'isError':True,'content':[{'type':'text','text':str(exc)}]}
    raise ValueError('Unsupported MCP method')


def main():
    for line in sys.stdin:
        try:
            request=json.loads(line)
            if 'id' not in request:continue
            try:
                response={'jsonrpc':'2.0','id':request['id'],'result':respond(request)}
            except ValueError as exc:
                response={'jsonrpc':'2.0','id':request['id'],'error':{'code':-32601,'message':str(exc)}}
        except (ValueError,TypeError):
            response={'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'Invalid JSON-RPC frame'}}
        print(json.dumps(response,ensure_ascii=False),flush=True)


if __name__=='__main__':main()
