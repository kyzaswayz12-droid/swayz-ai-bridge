import json
import sqlite3
from contextlib import closing

from ops.connector_health import switch_details


def test_cross_market_receipt_uses_original_target_and_signed_dollars():
    with closing(sqlite3.connect(":memory:")) as rot, closing(sqlite3.connect(":memory:")) as audit:
        rot.execute("CREATE TABLE rotation(slot PRIMARY KEY,report)")
        audit.execute("CREATE TABLE settings(key,value)")
        audit.execute("INSERT INTO settings VALUES('armed',3600)")
        audit.execute("CREATE TABLE switches(slot PRIMARY KEY,result)")
        for slot, target in [(1,"QQQ"),(2,"cash"),(3,"BTC")]:
            account = dict(positions={"BTC":1} if slot==1 else {"QQQ":2}, next_target={target:1},
                           decision_reason="highest_expected_return_after_switch_costs",fill="filled")
            data = dict(observed_at=slot*3600, books={"BTC":[],"QQQ":[]}, forecast={"BTC":.1,"QQQ":.2},
                        accounts={"all":account},training={"QQQ/up":[30,1.2]})
            rot.execute("INSERT INTO rotation VALUES(?,?)",(slot,json.dumps(data)))
        audit.execute("INSERT INTO switches VALUES(3,?)",(json.dumps(dict(chosen=1001.,held=1003.,cash=996.)),))
        rot.commit()
        audit.commit()
        report = switch_details(rot,audit)
        assert "held BTC, chose QQQ" in report[-1]
        assert "hold USD -2.00" in report[-1] and "cash USD +5.00" in report[-1]
        rot.rollback()
        audit.rollback()
        rot.execute("""UPDATE rotation SET report=json_remove(report,'$.forecast.QQQ')""")
        rot.commit()
        assert "awaiting an eligible" in switch_details(rot,audit)[-1]
