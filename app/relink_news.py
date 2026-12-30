"""Re-check stored news links: python -m app.relink_news [--apply]. Default is a dry run."""

import sys

from app.db import session
from app.services.news import relink_stored_news


def main() -> None:
    apply = "--apply" in sys.argv[1:]
    with session.SessionLocal() as db:
        for result in relink_stored_news(db):
            print(
                f"{'/'.join(result.symbols)}: kept={result.kept} "
                f"removed={result.removed} added={result.added}"
            )
        if apply:
            db.commit()
        else:
            db.rollback()
    print("Applied." if apply else "Dry run: nothing changed. Use --apply to save.")


if __name__ == "__main__":
    main()
