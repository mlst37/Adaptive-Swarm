"""Reproduce the sealed A0 model from the original ZIP without modifying a release."""
from pathlib import Path
import tempfile
import sys
from main import config
from swarm.importer import *

def verify(path):
    with tempfile.TemporaryDirectory() as tmp:
        home=Path(tmp)
        first=import_data(path,home,config())
        second=import_data(path,home,config())
        assert first['normalized']==second['normalized'] and second['inserted']==0
        db=training_db(home/'training'/'experience.sqlite3')
        prior=fit(db,"WHERE rid>='18528' AND rid<'18535'")
        later=db.execute("select * from samples where rid>='18535' and rid<'18542'").fetchall()
        db.close()
        assert prior==model()['table']
        assert first['inserted']==36241
        result=dict(first=first,second_inserted=second['inserted'],risk_base=quality({},later),
                    risk_A0=quality(prior,later),profile=digest(model()))
        print(json.dumps({k:v for k,v in result.items() if k!='first'},indent=2))
        return result

if __name__=='__main__':
    data=verify(Path(sys.argv[1]))
    if len(sys.argv)>2:
        with open(sys.argv[2],'xb') as f:f.write(canonical(data))
