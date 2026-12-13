"""Launch SmartEnergy Studio in your local browser. No external web service."""
import argparse
from getpass import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
from urllib.parse import urlsplit, parse_qs
import webbrowser

from studio import Studio, make_demo

ROOT=Path(__file__).resolve().parent


def make_server(studio, port=8765):
    token=secrets.token_urlsafe(32)
    class Handler(BaseHTTPRequestHandler):
        def send(self,code,data,content_type='application/json'):
            if not isinstance(data,bytes): data=json.dumps(data,ensure_ascii=False,allow_nan=False).encode('utf-8')
            self.send_response(code); self.send_header('Content-Type',content_type); self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers(); self.wfile.write(data)
        def host_ok(self):
            return self.headers.get('Host')==f'127.0.0.1:{self.server.server_port}'
        def do_GET(self):
            if not self.host_ok(): self.send(403,{'error':'Use the exact local URL'}); return
            u=urlsplit(self.path)
            static={'/':('index.html','text/html; charset=utf-8'),'/style.css':('style.css','text/css; charset=utf-8'),'/ui.js':('ui.js','application/javascript; charset=utf-8')}
            if u.path in static:
                name,ctype=static[u.path]; self.send(200,(ROOT/'web'/name).read_bytes(),ctype); return
            if u.path=='/api/session': self.send(200,{'token':token}); return
            if u.path=='/api/health': self.send(200,{'status':'ok','mode':studio.mode}); return
            if u.path=='/api/state':
                try:
                    q=parse_qs(u.query); self.send(200,studio.state(device=q.get('device',[None])[0],source=q.get('source',[None])[0],minutes=int(q.get('minutes',['180'])[0])))
                except Exception as exc: self.send(400,{'error':str(exc)})
                return
            self.send(404,{'error':'Not found'})
        def do_POST(self):
            if not self.host_ok() or not secrets.compare_digest(self.headers.get('X-Studio-Token',''),token): self.send(403,{'error':'Invalid local session'}); return
            if self.headers.get('Origin') not in (None,f'http://127.0.0.1:{self.server.server_port}'): self.send(403,{'error':'Cross-origin requests disabled'}); return
            try:
                action={'/api/start':studio.start,'/api/stop':studio.stop,'/api/aggregate':studio.aggregate,'/api/backup':studio.backup}.get(self.path)
                if action is None: self.send(404,{'error':'Not found'}); return
                self.send(200,{'ok':True,'result':action()})
            except Exception as exc: self.send(400,{'error':str(exc)})
        def log_message(self,fmt,*args):
            if self.path.startswith('/api/state') or self.path.startswith('/api/session'): return
            super().log_message(fmt,*args)
    return ThreadingHTTPServer(('127.0.0.1',port),Handler)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    modes=p.add_mutually_exclusive_group(); modes.add_argument('--demo',action='store_true'); modes.add_argument('--view',type=Path); modes.add_argument('--mqtt',action='store_true')
    p.add_argument('--port',type=int,default=8765); p.add_argument('--no-browser',action='store_true')
    args=p.parse_args(); data=ROOT/'data'; data.mkdir(exist_ok=True)
    if args.demo:
        path=data/'demo.sqlite3'
        if not path.exists(): make_demo(path)
        studio=Studio(path,'demo')
    elif args.view: studio=Studio(args.view,'view')
    else: studio=Studio(data/('mqtt.sqlite3' if args.mqtt else 'studio.sqlite3'),'mqtt' if args.mqtt else 'local')
    server=None
    try:
        server=make_server(studio,args.port)
        if args.mqtt:
            try: import paho.mqtt.client
            except ImportError: raise SystemExit('Install optional MQTT dependency: python -m pip install -r requirements-mqtt.txt')
            host=os.getenv('MQTT_HOST','127.0.0.1'); port=int(os.getenv('MQTT_PORT','1883')); user=os.getenv('MQTT_USER','backend')
            password=os.getenv('MQTT_PASS') or getpass('MQTT password: ')
            studio.connect_mqtt(host,port,user,password)
        url=f'http://127.0.0.1:{server.server_port}'
        print('SmartEnergy Studio |',studio.mode,'|',studio.path,flush=True)
        print('Open:',url,'| Ctrl+C to stop',flush=True)
        if not args.no_browser: webbrowser.open(url)
        server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        if server: server.server_close()
        studio.close()

if __name__=='__main__': main()
