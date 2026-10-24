"""Explicitly configured server entry point for the v0.2 authenticated Console."""
import json,os
from pathlib import Path
import uvicorn
from .accounts import Accounts
from .v2_app import create_app
from .v2_client import OwnerClient

def main():
 config=json.loads(Path(os.environ.get('AGENTONE_CONSOLE_CONFIG','/run/secrets/console-v02.json')).read_text())
 if set(config)!={'bind','port','origins','secure_cookie','provider_origin'}:raise ValueError('Explicit Console configuration required')
 if type(config['secure_cookie']) is not bool or type(config['port']) is not int:raise ValueError('Invalid Console configuration')
 app=create_app(Accounts(os.environ.get('AGENTONE_IDENTITY_DATA','/identity')),tuple(config['origins']),secure_cookie=config['secure_cookie'],client=OwnerClient('/run/secrets/users.json',provider_origin=config['provider_origin']))
 uvicorn.run(app,host=config['bind'],port=config['port'],log_level='warning',access_log=False)

if __name__=='__main__':main()
