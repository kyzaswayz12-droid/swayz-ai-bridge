"""Independent local bridge diagnostics; no external provider or Slack calls."""
import http.client
import json

def bridge_health():
    """Check readiness and rejection of unsigned requests on dedicated loopback port.
    Process ownership of the listener must be verified separately before acceptance.
    """
    checks=(("GET","/health",None,200),("POST","/slack/events",b"{}",401))
    for method,path,body,expected in checks:
        connection=http.client.HTTPConnection("127.0.0.1",18080,timeout=3)
        try:
            connection.request(method,path,body=body,headers={"Content-Type":"application/json"})
            response=connection.getresponse()
            data=response.read(4097)
            if response.status!=expected or len(data)>4096:
                return False
            if method=="GET" and json.loads(data)!={"ok":True}:
                return False
        except (OSError,ValueError,http.client.HTTPException):
            return False
        finally:
            connection.close()
    return True

def worker_health(ca_file):
    """Private worker endpoint; verify TLS hostname/IP and CA, never use auth keys."""
    import ssl
    from pathlib import Path
    from .release_stage_service import read_fixed
    connection=None
    try:
        ca=read_fixed(Path(ca_file),65536)
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version=ssl.TLSVersion.TLSv1_2
        context.load_verify_locations(cadata=ca.decode("ascii"))
        if not context.check_hostname or context.verify_mode!=ssl.CERT_REQUIRED:
            return False
        connection=http.client.HTTPSConnection("10.106.0.3",8443,timeout=3,context=context)
        # No authorised operation, no valid signature, no replay-ledger write.
        connection.request("POST","/control",body=b"{}",headers={"Content-Type":"application/json"})
        response=connection.getresponse()
        data=response.read(4097)
        return (response.status==403 and len(data)<=4096
                and json.loads(data)=={"detail":"Control request rejected"})
    except (OSError,ValueError,PermissionError,http.client.HTTPException):
        return False
    finally:
        if connection is not None:
            connection.close()

def runtime_health_probe(target,pid,commit):
    """Functional evidence only; observer separately verifies process identity."""
    from .release_authority import SHA
    if type(pid) is not int or pid<=1 or not isinstance(commit,str) or not SHA.fullmatch(commit):
        return False
    if target=="slack-bridge":
        return bridge_health()
    if target=="development-agent":
        return worker_health("/etc/swayz-arm/worker-health-ca.pem")
    return False
