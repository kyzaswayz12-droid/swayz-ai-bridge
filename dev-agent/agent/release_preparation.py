"""Read-only preparation of unsigned release proposals from successful CI."""
import hashlib
from .release_authority import REPOSITORY,SHA,digest
from .release_decisions import HOSTS
from .release_staging import verify_ci,MAX_ARCHIVE
from .release_retrieval import build_archive
from .release_transaction import archive_files

def prepare_proposal(reader,*,host,target,commit,current_commit,ci_run_id,now,approved_files):
    if (HOSTS.get(host)!=target or not isinstance(commit,str) or not SHA.fullmatch(commit)
            or not isinstance(current_commit,str) or not SHA.fullmatch(current_commit)
            or commit==current_commit or type(now) is not int or now<=0
            or not isinstance(approved_files,frozenset) or not approved_files):
        raise PermissionError("Exact reviewed release scope required")
    identity={"commit":commit,"ci_run_id":ci_run_id}
    ci=verify_ci(identity,reader)
    archive=build_archive(reader,commit,target)
    if not 1<=len(archive)<=MAX_ARCHIVE:
        raise PermissionError("Invalid release archive size")
    document={"version":1,"repository":REPOSITORY,"commit":commit,"previous_commit":current_commit,
              "target":target,"artifact_sha256":hashlib.sha256(archive).hexdigest(),
              "artifact_bytes":len(archive),"ci_run_id":ci_run_id,"issued_at":now,"expires_at":now+3600}
    files=archive_files(archive,document)
    if set(files)!=approved_files:
        raise PermissionError("Archive differs from reviewed file inventory")
    if verify_ci(identity,reader)!=ci:
        raise PermissionError("CI attempt changed during preparation")
    return {"state":"awaiting_independent_review","host":host,"document":document,
            "release_sha256":digest(document),"ci":ci,"execution_authorised":False},archive
