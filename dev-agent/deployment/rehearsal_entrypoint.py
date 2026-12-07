"""Dedicated bounded runtime rehearsal; never runs release candidate code."""
import os
import pwd
import signal
import threading

def main():
    uid=os.geteuid()
    if uid==0 or uid!=pwd.getpwnam("swayzrehearsal").pw_uid:
        raise PermissionError("Dedicated nonroot rehearsal identity required")
    stop=threading.Event()
    signal.signal(signal.SIGTERM,lambda *_:stop.set())
    signal.signal(signal.SIGINT,lambda *_:stop.set())
    # Bounded lifetime, no filesystem writes, network, subprocesses or imports
    # from a candidate generation. Runtime observer tests are separate.
    stop.wait(90)

if __name__=="__main__":
    main()
