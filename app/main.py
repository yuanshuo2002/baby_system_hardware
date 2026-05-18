from __future__ import annotations

from ui.desktop_app import SmartCribApp


def main() -> None:
    app = SmartCribApp()
    system = getattr(app, "_system", None)
    if system is not None:
        system.start()

    try:
        app.mainloop()
    finally:
        system = getattr(app, "_system", None)
        if system is not None:
            system.stop()


if __name__ == "__main__":
    main()
