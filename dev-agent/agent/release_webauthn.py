"""Independent WebAuthn authority adapter; no install permission."""
import sqlite3
import json
import base64
import re
from .release_passkey import b64

def decode(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_-]+",value):
        raise PermissionError("Invalid base64url")
    data=base64.urlsafe_b64decode(value+"="*((-len(value))%4))
    if b64(data)!=value:
        raise PermissionError("Noncanonical base64url")
    return data

class WebAuthnVerifier:
    def __init__(self,path,*,credential_id,public_key,initial_count,allow_synced=False,user_handle=None):
        if (not path or str(path)==":memory:" or not isinstance(credential_id,bytes)
                or not credential_id or not isinstance(public_key,bytes) or not public_key
                or type(initial_count) is not int or initial_count<0 or type(allow_synced) is not bool):
            raise PermissionError("Pinned credential policy required")
        self.id=credential_id
        self.key=public_key
        self.allow_synced=allow_synced
        self.user_handle=user_handle
        self.db=sqlite3.connect(path,isolation_level=None,timeout=5)
        self.db.execute("""CREATE TABLE IF NOT EXISTS arm_webauthn_counter(
            credential BLOB PRIMARY KEY, public_key BLOB NOT NULL, count INTEGER NOT NULL)""")
        self.db.execute("INSERT OR IGNORE INTO arm_webauthn_counter VALUES(?,?,?)",
                        (credential_id,public_key,initial_count))

    def __call__(self,*,assertion,expected_challenge,expected_origin,expected_rp_id,
                 credential_id,credential_public_key,require_user_verification):
        from webauthn import verify_authentication_response
        if (credential_id!=self.id or credential_public_key!=self.key
                or require_user_verification is not True
                or decode(assertion.get("rawId"))!=self.id or assertion.get("id")!=b64(self.id)):
            raise PermissionError("Wrong owner credential")
        response=assertion["response"]
        client=json.loads(decode(response["clientDataJSON"]))
        if client.get("crossOrigin",False) is not False or "topOrigin" in client:
            raise PermissionError("Cross-origin assertion forbidden")
        handle=response.get("userHandle")
        if handle is not None and (self.user_handle is None or decode(handle)!=self.user_handle):
            raise PermissionError("Wrong owner handle")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row=self.db.execute("SELECT public_key,count FROM arm_webauthn_counter WHERE credential=?",
                                (self.id,)).fetchone()
            if row is None or row[0]!=self.key:
                raise PermissionError("Credential record mismatch")
            result=verify_authentication_response(credential=assertion,
                expected_challenge=expected_challenge,expected_rp_id=expected_rp_id,
                expected_origin=expected_origin,credential_public_key=self.key,
                credential_current_sign_count=row[1],require_user_verification=True)
            # Version 2.2.0 enforces UV inside verify_authentication_response.
            # Independently inspect the signed authenticator UV flag as well.
            auth_data=decode(response["authenticatorData"])
            if len(auth_data)<37 or not (auth_data[32]&0x04):
                raise PermissionError("Owner verification flag missing")
            if result.credential_id!=self.id:
                raise PermissionError("Owner not verified")
            if not self.allow_synced and (result.credential_device_type.value!="single_device"
                                         or result.credential_backed_up):
                raise PermissionError("Synced passkeys not allowed by policy")
            self.db.execute("UPDATE arm_webauthn_counter SET count=? WHERE credential=?",
                            (result.new_sign_count,self.id))
            self.db.execute("COMMIT")
            return True
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def close(self):
        self.db.close()
