"""Run with isolated Python against the owner's immutable release ZIP."""
from pathlib import Path
from dataclasses import asdict
import hashlib, json, sys, tempfile, zipfile

archive = Path(sys.argv[1])
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
if digest != "737010552efacce3edd226c3eb2c7afbd5d685a8f819db11c00665efed044382":
    raise SystemExit("Wrong reference archive")
rows = []
with tempfile.TemporaryDirectory() as tmp:
    with zipfile.ZipFile(archive) as z:
        z.extractall(tmp)
    sys.path.insert(0, str(next(Path(tmp).glob("*/pulsecli/forecast.py")).parents[1]))
    from pulsecli.forecast import calculate_forecast, calculate_scenario
    from pulsecli.attendance import calculate_safety

    def capture(fn, *args):
        row = dict(fn=fn.__name__.removeprefix("calculate_"), args=args)
        try:
            row["result"] = asdict(fn(*args))
        except ValueError:
            row["invalid"] = True
        rows.append(row)

    for a, t in [(0,0),(0,1),(1,1),(3,4),(17,20),(16,20),(0,50),(8499,10000),(999999,1000000)]:
        for p in [1,50,75,85,99]:
            capture(calculate_safety,a,t,p)
            for n in [0,1,12,100]:
                capture(calculate_forecast,a,t,n,p)
                for fa, fs in [(0,0),(n,0),(0,n),(n//2,n//3),(n,1)]:
                    capture(calculate_scenario,a,t,n,p,fa,fs)
    for bad in [-1,1.5,True,None,"1"]:
        for fn,args in [(calculate_safety,[1,2,85]),(calculate_forecast,[1,2,5,85]),(calculate_scenario,[1,2,5,85,1,2])]:
            for i in range(len(args)):
                capture(fn,*args[:i],bad,*args[i+1:])
    for a,p in [(3,85),(0,0),(1,100)]:
        capture(calculate_safety,a,2,p)
        capture(calculate_forecast,a,2,1,p)
        capture(calculate_scenario,a,2,1,p,1,0)
out = Path(__file__).resolve().parents[1] / "tests/parity.json"
out.parent.mkdir(exist_ok=True)
out.write_bytes((json.dumps(dict(reference=digest,cases=rows), indent=1)+"\n").encode())
print(len(rows), "reference cases")
