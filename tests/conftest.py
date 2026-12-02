import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# las pruebas nunca mandan informes a Sentry
os.environ["KARAOKE_SENTRY_DSN"] = ""


def pytest_sessionfinish(session, exitstatus):
    """Cierra y borra las ventanas de Qt antes de que Python se apague.

    Si quedan widgets vivos mientras el intérprete se cierra, Qt puede romper el proceso
    al final aunque todas las pruebas hayan pasado.
    """
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        return
    app = QApplication.instance()
    if app is None:
        return
    for w in QApplication.topLevelWidgets():
        w.close()
        w.deleteLater()
    app.processEvents()
    app.sendPostedEvents(None, 0)
    app.processEvents()
