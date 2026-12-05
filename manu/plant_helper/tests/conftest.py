import sys, pathlib, pytest, warnings
warnings.filterwarnings("ignore")
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
CORPUS = ROOT / "input" / "Plant"

@pytest.fixture(scope="session")
def db(tmp_path_factory):
    from plant_helper.db import DB
    from plant_helper import ingest
    d = DB()
    d.report = ingest.ingest_dir(d, CORPUS, figures=True, out_dir=tmp_path_factory.mktemp("figs"))
    return d

@pytest.fixture(scope="session")
def _seed_nofig():
    from plant_helper.db import DB
    from plant_helper import ingest
    d = DB(); ingest.ingest_dir(d, CORPUS, figures=False); return d

@pytest.fixture()
def fresh_db(_seed_nofig):
    """An isolated copy of the ingested corpus, so a test may approve, retire and upload freely."""
    from plant_helper.db import DB
    d = DB(); _seed_nofig.c.backup(d.c); return d
