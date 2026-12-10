"""Loopback-only TLS MQTT/FTP simulator. This is not a production protocol server."""
import hashlib
import json
import pathlib
import socket
import socketserver
import ssl
import struct
import threading
import time

SERIAL='TESTA1SIM0001'
CODE='TESTCODE'


def read_exact(connection,count):
    result=b''
    while len(result)<count:
        chunk=connection.recv(count-len(result))
        if not chunk:return None
        result+=chunk
    return result


def packet(connection):
    header=read_exact(connection,1)
    if header is None:return None,None
    length=0;multiplier=1
    for _ in range(4):
        byte=read_exact(connection,1)
        if byte is None:return None,None
        length+=(byte[0]&127)*multiplier
        if not byte[0]&128:break
        multiplier*=128
    if length>1024*1024:raise ValueError('Oversized simulator packet')
    return header[0],read_exact(connection,length) if length else b''


def encode(header,body):
    size=len(body);result=bytes([header])
    while True:
        byte=size%128;size//=128
        result+=bytes([byte|128 if size else byte])
        if not size:return result+body


def text_field(payload,position):
    length=int.from_bytes(payload[position:position+2],'big')
    start=position+2
    return payload[start:start+length].decode(),start+length


class TLSServer(socketserver.ThreadingTCPServer):
    allow_reuse_address=True
    daemon_threads=True
    def __init__(self,owner,handler):
        self.owner=owner
        super().__init__(('127.0.0.1',0),handler)
    def get_request(self):
        connection,address=super().get_request();connection.settimeout(3)
        return self.owner.context.wrap_socket(connection,server_side=True),address
    def handle_error(self,request,client_address):
        # A test intentionally disconnects on pin mismatch and lost acknowledgements.
        pass


class MQTTHandler(socketserver.BaseRequestHandler):
    def send_report(self,body):
        topic=('device/'+SERIAL+'/report').encode()
        self.request.sendall(encode(0x30,len(topic).to_bytes(2,'big')+topic+json.dumps(body).encode()))
    def handle(self):
        owner=self.server.owner
        while True:
            header,payload=packet(self.request)
            if header is None:return
            kind=header>>4
            if kind==1:
                position=10
                _,position=text_field(payload,position)
                user,position=text_field(payload,position)
                password,position=text_field(payload,position)
                owner.mqtt_logins.append((user,password))
                accepted=user=='bblp' and password==CODE and owner.mode!='bad_login'
                self.request.sendall(b'\x20\x02\x00'+(b'\x00' if accepted else b'\x05'))
                if not accepted:return
            elif kind==8:
                self.request.sendall(b'\x90\x03'+payload[:2]+b'\x00')
            elif kind==3:
                topic,position=text_field(payload,0)
                if topic!='device/'+SERIAL+'/request':continue
                data=json.loads(payload[position:])
                if 'pushing' in data:
                    owner.status_requests+=1
                    state='RUNNING' if owner.mode=='busy' else 'IDLE'
                    self.send_report({'print':{'gcode_state':state,'sdcard':True}})
                elif data.get('print',{}).get('command')=='project_file':
                    body=data['print'];owner.starts.append(body)
                    owner.start_received.set()
                    if owner.mode=='hold_start':
                        time.sleep(2)
                        return
                    if owner.mode=='drop_start':return
                    if owner.mode=='status_only':
                        self.send_report({'print':{'gcode_state':'PREPARE','gcode_file':body['url']}})
                    else:
                        self.send_report({'print':{'command':'project_file','sequence_id':body['sequence_id'],
                            'result':'FAIL' if owner.mode=='reject_start' else 'SUCCESS'}})
            elif kind==12:self.request.sendall(b'\xd0\x00')
            elif kind==14:return


class FTPHandler(socketserver.BaseRequestHandler):
    def reply(self,value):self.request.sendall((value+'\r\n').encode())
    def data_connection(self):
        self.reply('150 Opening TLS data connection')
        connection,_=self.passive.accept();self.passive.close();self.passive=None
        connection.settimeout(3)
        wrapped=self.server.owner.context.wrap_socket(connection,server_side=True)
        self.server.owner.data_sessions.append(wrapped.session_reused)
        return wrapped
    def finish_data(self,connection):
        try:connection.unwrap().close()
        except (OSError,ssl.SSLError):connection.close()
        self.reply('226 Transfer complete')
    def handle(self):
        owner=self.server.owner;self.passive=None;user=''
        self.reply('220 Loopback PlateCycler simulator')
        stream=self.request.makefile('rb')
        try:
            for line in stream:
                command,_,argument=line.decode().strip().partition(' ')
                command=command.upper()
                if command=='USER':user=argument;self.reply('331 Password required')
                elif command=='PASS':
                    owner.ftp_logins.append((user,argument))
                    self.reply('230 Logged in' if user=='bblp' and argument==CODE else '530 Login failed')
                elif command in ('PBSZ','PROT','TYPE'):self.reply('200 OK')
                elif command=='PASV':
                    self.passive=socket.socket();self.passive.bind(('127.0.0.1',0));self.passive.listen(1);self.passive.settimeout(3)
                    port=self.passive.getsockname()[1]
                    self.reply(f'227 Passive (127,0,0,1,{port//256},{port%256})')
                elif command in ('NLST','STOR','RETR'):
                    if command=='STOR':owner.upload_requests+=1
                    connection=self.data_connection()
                    if command=='STOR':
                        data=b''
                        try:
                            while chunk:=connection.recv(65536):data+=chunk
                        finally:owner.files[argument]=data
                        owner.upload_started.set()
                        if owner.mode=='slow_upload':time.sleep(2)
                    elif command=='RETR':
                        data=owner.files.get(argument,b'')
                        if owner.mode=='corrupt_upload' and data:data=b'X'+data[1:]
                        connection.sendall(data)
                    else:
                        connection.sendall(('\r\n'.join(sorted(owner.files))+('\r\n' if owner.files else '')).encode())
                    self.finish_data(connection)
                elif command=='DELE':
                    if argument in owner.files:del owner.files[argument];self.reply('250 Deleted')
                    else:self.reply('550 Not found')
                elif command=='QUIT':self.reply('221 Goodbye');return
                else:self.reply('502 Unsupported simulator command')
        finally:
            stream.close()
            if self.passive:self.passive.close()


class SimulatedA1:
    def __init__(self,mode='success'):
        self.mode=mode;self.files={};self.starts=[];self.mqtt_logins=[];self.ftp_logins=[];self.data_sessions=[];self.status_requests=0;self.upload_requests=0
        self.upload_started=threading.Event()
        self.start_received=threading.Event()
        fixtures=pathlib.Path(__file__).parent/'fixtures'
        certificate=fixtures/'lan-test-cert.pem';key=fixtures/'lan-test-key.pem'
        self.pin=hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate.read_text())).hexdigest()
        self.context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.minimum_version=ssl.TLSVersion.TLSv1_2
        self.context.maximum_version=ssl.TLSVersion.TLSv1_2
        self.context.load_cert_chain(certificate,key)
        self.mqtt=TLSServer(self,MQTTHandler);self.ftp=TLSServer(self,FTPHandler)
        self.threads=[]
    def __enter__(self):
        for server in (self.mqtt,self.ftp):
            thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':0.05},daemon=True)
            thread.start();self.threads.append(thread)
        return self
    def __exit__(self,*args):
        for server in (self.mqtt,self.ftp):server.shutdown();server.server_close()
        for thread in self.threads:thread.join(3)
    def adapter(self,plugin,**options):
        return plugin.BambuLANTransport('127.0.0.1',SERIAL,CODE,self.pin,self.pin,
            mqtt_port=self.mqtt.server_address[1],ftp_port=self.ftp.server_address[1],timeout=2,allow_loopback=True,**options)
