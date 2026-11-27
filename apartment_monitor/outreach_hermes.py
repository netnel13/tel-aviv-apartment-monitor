"""Restricted client for Hermes' local WhatsApp bridge; no agent gateway runs."""
import json
from urllib.request import Request, build_opener, ProxyHandler

from .outreach import BASE, root, settings, test_phone

PORT = 3037


def request(path, data=None):
    # No proxy or redirects: WhatsApp credentials/messages stay on loopback.
    from urllib.request import HTTPRedirectHandler
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            raise ValueError('Bridge redirects are forbidden')
    opener = build_opener(ProxyHandler({}), NoRedirect())
    req = Request(f'http://127.0.0.1:{PORT}{path}',
                  data=json.dumps(data).encode() if data is not None else None,
                  headers={'Content-Type': 'application/json'})
    with opener.open(req, timeout=70) as response:
        return json.load(response)


def health():
    result = request('/health')
    expected = str((root() / 'whatsapp-session').resolve())
    if result.get('session') != expected:
        raise ValueError('Wrong WhatsApp bridge session on test port')
    return result


def deliver(recipient, message):
    if settings().get('OUTREACH_LIVE_ENABLED') != '1' or recipient != test_phone():
        raise ValueError('WhatsApp test destination is blocked')
    if health().get('status') != 'connected':
        raise ValueError('Link WhatsApp before sending')
    result = request('/send', {'chatId': recipient.lstrip('+') + '@s.whatsapp.net',
                               'message': message})
    if result.get('success') is not True or not result.get('messageId'):
        raise RuntimeError('WhatsApp did not acknowledge submission')
    # This is submission acknowledgment, not proof that a phone read/received it.
    return result['messageId']


def main():
    import os
    import shutil
    import sys
    command = sys.argv[1] if len(sys.argv) > 1 else 'health'
    if command == 'health':
        print(health().get('status'))
        return
    if command != 'bridge':
        raise SystemExit('Use: python -m apartment_monitor.outreach_hermes bridge|health')
    if settings().get('OUTREACH_LIVE_ENABLED') != '1':
        raise SystemExit('WhatsApp integration is disabled; use Telegram copyable inquiries')
    node = shutil.which('node')
    if not node:
        raise SystemExit('Node.js 18+ is required')
    source = BASE / 'monitor-data/hermes-source/scripts/whatsapp-bridge/bridge.js'
    session = root() / 'whatsapp-session'
    session.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = os.environ.copy()
    env.update(WHATSAPP_MODE='self-chat', WHATSAPP_DM_POLICY='allowlist',
               WHATSAPP_ALLOWED_USERS=test_phone().lstrip('+'),
               WHATSAPP_GROUP_POLICY='disabled', WHATSAPP_SEND_READ_RECEIPTS='false',
               WHATSAPP_REPLY_PREFIX='')
    for kind in ('IMAGE', 'DOCUMENT', 'AUDIO'):
        env[f'HERMES_{kind}_CACHE_DIR'] = str(root() / 'cache' / kind.lower())
    # Start only the transport. No Hermes gateway / automatic AI replies.
    os.execve(node, [node, str(source), '--port', str(PORT), '--session', str(session)], env)


if __name__ == '__main__':
    main()
