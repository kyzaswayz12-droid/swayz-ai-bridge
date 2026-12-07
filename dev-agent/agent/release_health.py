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
