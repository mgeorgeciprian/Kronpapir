"""Face variantele WebP (480, 800, 1200 px) ale pozelor din static/images/foto/, pentru srcset.

Rulează după ce adaugi o poză nouă: `python -m tools.foto_variante` (sau `--force` ca să le refaci).
"""
import argparse

from editorial import stock_photos


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--force", action="store_true", help="refă toate variantele")
    args = p.parse_args(argv)
    written = stock_photos.make_variants(force=args.force)
    for path in written:
        print(path.relative_to(stock_photos.BASE_DIR), path.stat().st_size // 1024, "KB")
    print(f"{len(written)} variante scrise")


if __name__ == "__main__":
    main()
