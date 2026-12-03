import json, sqlite3, threading, time, os, hmac
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote
ROOT = Path(__file__).resolve().parent.parent
WEATHER = json.loads((ROOT / 'weather.json').read_text())
lock = threading.Lock()
alerts = {}
control = {'weather': 'ok', 'receiver': 'ok'}
class Handler(BaseHTTPRequestHandler):
    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(body))); self.end_headers()
        try: self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError): pass
    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/health': return self.reply(200, {'status':'ok'})
        if path.startswith('/transactions/'):
            with sqlite3.connect(ROOT / 'transactions.sqlite') as db:
                db.row_factory = sqlite3.Row
                row = db.execute('SELECT * FROM transactions WHERE transaction_id=?',(unquote(path.split('/')[-1]),)).fetchone()
            return self.reply(200,dict(row)) if row else self.reply(404,{'error':'not found'})
        if path.startswith('/weather/'):
            key = os.environ.get('WEATHER_API_KEY', '')
            if not key or not hmac.compare_digest(self.headers.get('X-API-Key',''), key): return self.reply(401,{'error':'unauthorized'})
            if control['weather'] == 'unavailable': return self.reply(503,{'error':'weather unavailable'})
            if control['weather'] == 'slow': time.sleep(3)
            row = WEATHER.get(unquote(path.split('/')[-1]))
            return self.reply(200,row) if row else self.reply(404,{'error':'unknown city'})
        if path == '/notifications':
            with lock: return self.reply(200,list(alerts.values()))
        return self.reply(404,{'error':'not found'})
    def do_POST(self):
        try: data = json.loads(self.rfile.read(int(self.headers.get('Content-Length',0))))
        except (ValueError, TypeError): return self.reply(400,{'error':'invalid JSON'})
        if self.path == '/control':
            if not isinstance(data,dict) or any(k not in control or v not in ('ok','unavailable','slow','once') for k,v in data.items()): return self.reply(400,{'error':'invalid control'})
            control.update(data); return self.reply(200,control)
        if self.path == '/reset':
            with lock: alerts.clear(); control.update(weather='ok',receiver='ok')
            return self.reply(200,{'reset':True})
        if self.path == '/notifications':
            if not isinstance(data,dict) or not data.get('event_id'): return self.reply(400,{'error':'event_id required'})
            with lock:
                if control['receiver'] == 'once': control['receiver']='ok'; return self.reply(503,{'error':'temporary failure'})
                if control['receiver'] == 'unavailable': return self.reply(503,{'error':'receiver unavailable'})
                if control['receiver'] == 'slow': time.sleep(3)
                key=data['event_id']; existed=key in alerts; alerts.setdefault(key,data)
            return self.reply(200 if existed else 201,{'accepted':True,'duplicate':existed})
        return self.reply(404,{'error':'not found'})
if __name__ == '__main__':
    if not os.environ.get('WEATHER_API_KEY'): raise SystemExit('Set WEATHER_API_KEY before starting services')
    ThreadingHTTPServer(('127.0.0.1',8765),Handler).serve_forever()
