__all__ = ["SmartCribApp"]


def __getattr__(name):
    if name == "SmartCribApp":
        from .desktop_app import SmartCribApp

        return SmartCribApp
    raise AttributeError(name)
