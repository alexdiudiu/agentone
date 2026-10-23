"""Operator-only local provisioning. Password is read from TTY, never an argument."""
import argparse,getpass,json
from dataclasses import asdict
from .accounts import Accounts

def main():
    p=argparse.ArgumentParser();p.add_argument('--data',required=True);sub=p.add_subparsers(dest='operation',required=True)
    create=sub.add_parser('create');create.add_argument('--username',required=True);create.add_argument('--owner',required=True);create.add_argument('--role',choices=['developer','admin'],default='developer')
    disable=sub.add_parser('disable');disable.add_argument('--account-id',required=True)
    args=p.parse_args();accounts=Accounts(args.data)
    if args.operation=='create':
        password=getpass.getpass('Password (12–128 characters): ')
        if password!=getpass.getpass('Confirm password: '):raise SystemExit('Passwords do not match')
        print(json.dumps(asdict(accounts.create(args.username,password,args.owner,args.role))))
    else:accounts.disable(args.account_id);print('Account disabled; all login sessions revoked.')
if __name__=='__main__':main()
