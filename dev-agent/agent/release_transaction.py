"""Transactional release generation prototype. No production adapter.

A trusted caller supplies independently authenticated archive bytes and a
private fixture root. No shell, imports from candidates, service management,
database migration, or production activation. Recovery rolls back uncertain
switches; it never automatically repeats an installation.
"""
import fcntl
import hashlib
import io
import json
import os
import stat
import tempfile
import zipfile
from pathlib import Path
from contextlib import contextmanager
from .release_authority import SHA,canonical,digest,verify_admission,ReleaseAdmission
from .release_staging import allowed_path,MAX_ARCHIVE,MAX_EXPANDED,MAX_FILES,verify_ci


def sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(path,data):
    fd,name=tempfile.mkstemp(prefix=".arm-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name,path)
        sync_dir(path.parent)
    finally:
        if os.path.lexists(name):
            os.unlink(name)


def archive_files(data,admission):
    if (not isinstance(data,bytes) or len(data)!=admission["artifact_bytes"]
            or not 1<=len(data)<=MAX_ARCHIVE
            or hashlib.sha256(data).hexdigest()!=admission["artifact_sha256"]):
        raise PermissionError("Signed archive mismatch")
    files={}
    seen=set()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries=z.infolist()
        if not 1<=len(entries)<=MAX_FILES or sum(e.file_size for e in entries)>MAX_EXPANDED:
            raise PermissionError("Archive limits exceeded")
        for e in entries:
            mode=e.external_attr>>16
            if (e.is_dir() or not allowed_path(e.filename,admission["target"])
                    or e.filename.casefold() in seen or stat.S_IFMT(mode) not in (0,stat.S_IFREG)
                    or mode&0o7000 or e.flag_bits&1
                    or e.compress_type not in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)):
                raise PermissionError("Unsafe release member")
            seen.add(e.filename.casefold())
            content=z.read(e)
            if len(content)!=e.file_size:
                raise PermissionError("Member size mismatch")
            files[e.filename]=content
    return files


class ReleaseTransaction:
    """Fixture-only filesystem transaction; root installation not wired."""
    def __init__(self,root):
        self._initialize(root,production=False)

    def _initialize(self,root,*,production):
        self.root=Path(root)
        # Explicit fixture boundary, not a configurable production path.
        if (not self.root.is_absolute() or self.root.resolve()!=self.root
                or (not production and not self.root.name.startswith("arm-fixture-")) or not self.root.is_dir()):
            raise PermissionError("Isolated ARM fixture root required")
        if self.root.stat().st_uid!=os.geteuid() or self.root.stat().st_mode&0o077:
            raise PermissionError("Private fixture required")
        if production:
            if os.geteuid()!=0:
                raise PermissionError("Root release manager required")
            for parent in (self.root,*self.root.parents):
                info=parent.stat()
                if parent.resolve()!=parent or info.st_uid!=0 or info.st_mode&0o022:
                    raise PermissionError("Protected release ancestry required")
        self.generations=self.root/"generations"
        self.generations.mkdir(mode=0o700,exist_ok=True)
        if self.generations.resolve()!=self.generations or self.generations.stat().st_mode&0o077 or self.generations.stat().st_uid!=os.geteuid():
            raise PermissionError("Private generation directory required")
        self.current=self.root/"current.json"
        self.journal=self.root/"transaction.json"

    @contextmanager
    def lock(self):
        fd=os.open(self.root/".lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def read(self,path):
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            info=os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_size>1024*1024 or info.st_mode&0o077:
                raise PermissionError("Private record required")
            return json.loads(f.read(1024*1024+1))

    def materialize(self,commit,files):
        if not SHA.fullmatch(commit):
            raise ValueError("Exact generation required")
        folder=self.generations/commit
        folder.mkdir(mode=0o700)
        hashes={}
        for name,content in sorted(files.items()):
            if not isinstance(content,bytes) or not any(allowed_path(name,t) for t in ("development-agent","slack-bridge")):
                raise PermissionError("Invalid fixture member")
            dest=folder/name
            dest.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            fd=os.open(dest,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400)
            with os.fdopen(fd,"wb") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            hashes[name]=hashlib.sha256(content).hexdigest()
        write_atomic(folder/"manifest.json",canonical(hashes))
        for directory,dirs,names in os.walk(folder,topdown=False):
            sync_dir(Path(directory))
        sync_dir(self.generations)
        return hashes

    def verify_generation(self,commit,expected):
        if not SHA.fullmatch(commit):
            raise PermissionError("Invalid generation")
        folder=self.generations/commit
        if folder.resolve()!=folder or not folder.is_dir():
            raise PermissionError("Generation unavailable")
        if self.read(folder/"manifest.json")!=expected:
            raise PermissionError("Manifest mismatch")
        actual={}
        total=0
        for directory,dirs,names in os.walk(folder,followlinks=False):
            for d in dirs:
                p=Path(directory)/d
                if p.is_symlink():
                    raise PermissionError("Unexpected generation link")
            for n in names:
                p=Path(directory)/n
                rel=p.relative_to(folder).as_posix()
                if rel=="manifest.json":
                    continue
                if rel not in expected or p.is_symlink():
                    raise PermissionError("Unexpected generation file")
                fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fd,"rb") as f:
                    info=os.fstat(f.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_size>MAX_EXPANDED:
                        raise PermissionError("Unsafe generation file")
                    total+=info.st_size
                    if total>MAX_EXPANDED:
                        raise PermissionError("Generation too large")
                    actual[rel]=hashlib.sha256(f.read(info.st_size+1)).hexdigest()
        if actual!=expected:
            raise PermissionError("Generation bytes differ")

    def seed_fixture(self,commit,files):
        with self.lock():
            if os.path.lexists(self.current) or os.path.lexists(self.journal):
                raise PermissionError("Fixture already initialized")
            hashes=self.materialize(commit,files)
            write_atomic(self.current,canonical({"commit":commit,"files":hashes}))

    def recover(self, *, restore_service=None):
        with self.lock():
            return self._recover(restore_service=restore_service)

    def _recover(self, *, restore_service=None):
        if not self.journal.exists():
            return {"state":"no_transaction"}
        j=self.read(self.journal)
        if j["state"] in ("committed","rolled_back"):
            expected=j["next"] if j["state"]=="committed" else j["previous"]
            self.verify_generation(expected["commit"],expected["files"])
            if self.read(self.current)!=expected:
                raise PermissionError("Terminal transaction pointer mismatch")
            return j
        if j["state"] not in ("prepared","switch_pending","validation_pending","rollback_pending"):
            raise PermissionError("Unknown transaction state")
        previous=j["previous"]
        self.verify_generation(previous["commit"],previous["files"])
        current=self.read(self.current)
        if current not in (previous,j["next"]):
            raise PermissionError("Unexpected current generation; manual recovery required")
        j["state"]="rollback_pending"
        write_atomic(self.journal,canonical(j))
        write_atomic(self.current,canonical(previous))
        if j.get("service_managed",False):
            if restore_service is None or restore_service(self.generations/previous["commit"]) is not True:
                raise PermissionError("Previous service restoration not verified")
        j["state"]="rolled_back"
        write_atomic(self.journal,canonical(j))
        return j

    def install_fixture(self,release,approval,*,policy,reader,archive,validate):
        """Only fixture callback; no host service or subprocess invocation."""
        return self._install(release,approval,policy=policy,reader=reader,archive=archive,validate=validate)

    def _install(self,release,approval,*,policy,reader,archive,validate,restore_service=None):
        with self.lock():
            if self.journal.exists():
                previous_transaction=self.read(self.journal)
                if previous_transaction["state"] not in ("committed","rolled_back"):
                    raise PermissionError("Recover interrupted transaction first")
            old=self.read(self.current)
            if old["commit"]!=policy["current_commit"]:
                raise PermissionError("Installed baseline changed")
            self.verify_generation(old["commit"],old["files"])
            admission=verify_admission(release,approval,**policy)
            verify_ci(admission,reader)
            files=archive_files(archive,admission)
            ledger=ReleaseAdmission(self.root/"claims.db")
            try:
                ledger.claim(release,approval,**policy)
            finally:
                ledger.close()
            hashes=self.materialize(admission["commit"],files)
            new={"commit":admission["commit"],"files":hashes}
            self.verify_generation(new["commit"],new["files"])
            j={"state":"prepared","release_sha256":admission["release_sha256"],
                "previous":old,"next":new,"execution_authorised":False,
                "service_managed":restore_service is not None}
            write_atomic(self.journal,canonical(j))
            try:
                j["state"]="switch_pending"
                write_atomic(self.journal,canonical(j))
                write_atomic(self.current,canonical(new))
                j["state"]="validation_pending"
                write_atomic(self.journal,canonical(j))
                if validate(self.generations/new["commit"]) is not True:
                    raise PermissionError("Candidate validation failed")
                self.verify_generation(new["commit"],new["files"])
                j["state"]="committed"
                write_atomic(self.journal,canonical(j))
                return j
            except Exception:
                self._recover(restore_service=restore_service)
                raise
