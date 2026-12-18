"""Offline emergency credential recovery, using the same validators/storage as app.py.
Stop ClassControl and back up its volume before running. Never run against a live server.
"""
import argparse
import getpass

import app


def recover_token(token, group=None, legacy=False):
    if not (app.DATA / "server.json").is_file():
        raise ValueError("server.json does not exist; start the server in OPEN mode first")
    app.initialize_server_config()
    cfg = app.server_config
    token = app.valid_token(token, new=True)
    if legacy:
        app.save_server_config({**cfg,"legacy_token":token})
    else:
        g=next((x for x in cfg["groups"] if x["id"]==group),None)
        if g is None:
            g=next((x for x in cfg["groups"] if x["name"]==group),None)
        if g is None:
            raise ValueError("group not found")
        app.save_server_config({**cfg,"groups":[{**x,"token":token} if x["id"]==g["id"] else x for x in cfg["groups"]]})


def recover_account(username, password):
    if not (app.DATA / "auth.json").is_file():
        raise ValueError("auth.json does not exist: configure ADMIN_USER / ADMIN_PASSWORD in the bootstrap env instead")
    u, p = app.valid_account(username, password)
    app.save_credentials(u, app.make_password(p), "managed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=["token", "account"])
    parser.add_argument("--offline-confirm", action="store_true", help="I stopped the server and backed up its volume")
    scope=parser.add_mutually_exclusive_group()
    scope.add_argument("--group",help="existing group name or ID")
    scope.add_argument("--legacy",action="store_true",help="unassigned OPEN-only token")
    args = parser.parse_args()
    if not args.offline_confirm:
        parser.error("stop the server, back up the volume, then pass --offline-confirm")
    if args.target == "token":
        if not (args.group or args.legacy):
            parser.error("token recovery requires --group NAME or --legacy")
        token = getpass.getpass("New client token: ")
        if token != getpass.getpass("Confirm client token: "):
            parser.error("tokens do not match")
        recover_token(token,args.group,args.legacy)
    else:
        u = input("New administrator username: ")
        p = getpass.getpass("New administrator password: ")
        if p != getpass.getpass("Confirm password: "):
            parser.error("passwords do not match")
        recover_account(u, p)
    print("Saved. Start ClassControl only after checking the intended credentials.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError):
        raise SystemExit("Recovery failed; check inputs, permissions, and the backed-up volume.") from None
