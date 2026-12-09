"""Static checks for proposed, inactive research units."""
from pathlib import Path
import shlex

ROOT=Path(__file__).resolve().parents[1]/"ops"/"intelligence-research"
BASE="/var/lib/swayz-intelligence/research.sqlite"


def directives(path,section):
    active=False
    result={}
    for line in path.read_text().splitlines():
        line=line.strip()
        if line.startswith("["):
            active=line==f"[{section}]"
        elif active and line and not line.startswith(("#",";")):
            key,value=line.split("=",1)
            result.setdefault(key,[]).append(value)
    return result


def test_research_service_isolation_and_gates():
    for mode,required in (
        ("capture",("capture",)),
        ("settle",("capture","settlement")),
        ("train",("capture","settlement","training")),
    ):
        path=ROOT/f"swayz-intelligence-{mode}.service"
        unit=directives(path,"Unit")
        service=directives(path,"Service")
        gates=unit["ConditionPathExists"]
        for name in required:
            assert f"/etc/swayz-intelligence/approved-{name}" in gates
        for key,value in {
            "Type":"oneshot","PrivateNetwork":"yes","PrivateTmp":"yes",
            "ProtectSystem":"strict","ProtectHome":"yes","NoNewPrivileges":"yes",
            "StateDirectory":"swayz-intelligence","StateDirectoryMode":"0700",
            "UMask":"0077","CPUQuota":"50%",
        }.items():
            assert service[key]==[value]
        assert service["CapabilityBoundingSet"]==["CAP_DAC_READ_SEARCH"]
        assert service["MemoryMax"]==["1G" if mode=="train" else "512M"]
        assert "TimeoutStartSec" in service
        args=shlex.split(service["ExecStart"][0])
        assert args[1:6]==["-B","-m","trading.scenarios.intelligence_worker",mode,BASE]
        assert "--choices" not in args
        assert not any(k in service for k in ("ExecStartPre","ExecStartPost","ExecStop","ReadWritePaths"))
        if mode!="capture":
            assert BASE in gates


def test_research_timer_intervals():
    for mode,interval in (("capture","15s"),("settle","60s")):
        timer=directives(ROOT/f"swayz-intelligence-{mode}.timer","Timer")
        assert timer["OnUnitInactiveSec"]==[interval]
        assert "OnCalendar" not in timer
    train=directives(ROOT/"swayz-intelligence-train.timer","Timer")
    assert train["OnCalendar"]==["*-*-* 04:30:00 UTC"]
    assert train["Persistent"]==["false"]
