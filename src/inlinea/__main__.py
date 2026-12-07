import logging
import sys
import os


def main():
    # Run with INLINEA_DEBUG=1 for more detail
    logging.basicConfig(
        level=logging.DEBUG if os.environ.get("INLINEA_DEBUG") else logging.WARNING,
        format="inlinea %(levelname)s %(name)s: %(message)s")
    # The cairo renderer avoids warnings some GPU drivers print; a renderer the
    # user has chosen still wins
    os.environ.setdefault("GSK_RENDERER", "cairo")
    from inlinea.app import PDFApplication
    app = PDFApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
