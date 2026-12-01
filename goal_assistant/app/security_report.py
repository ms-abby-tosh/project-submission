"""Developer tool: print the security log and the plain-language monitoring.  Run with:  python -m app.security_report

Deliberately NOT a command inside the app, because the log contains what
every household member typed.
"""

import sys

from app import db
from app.cli import DB_PATH
from app import monitoring, security
from app.security import report


def main(argv: list[str]) -> None:
    conn = db.connect(str(DB_PATH))
    if len(argv) > 2 and argv[1] == "--resume":
        done = security.resume(conn, argv[2])
        print(f"{argv[2]} resumed." if done else f"{argv[2]} was not paused.")
        conn.close()
        return
    days = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 7
    for line in security.paused_lines(conn):       # 6.1: paused for developer review
        print(line)
    print(report(conn, days))
    print()
    print(monitoring.report(conn, days))
    conn.close()


if __name__ == "__main__":
    main(sys.argv)
