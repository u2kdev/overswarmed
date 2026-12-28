"""
run_gui.py — запуск GUI наземной станции роя.

Использование:
    python run_gui.py                     # конфиг по умолчанию
    python run_gui.py --config путь.yaml  # свой конфиг

Перед запуском поднимите симулятор (для теста):
    python simulator/fake_drone.py -n 3
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication

from gui import theme
from gui.main_window import MainWindow


def main():
    parser = argparse.ArgumentParser(description="GUI наземной станции роя")
    parser.add_argument("--config", default=None, help="путь к swarm.yaml")
    args = parser.parse_args()

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    theme.qapp_fonts(app)
    app.setStyleSheet(theme.stylesheet())

    win = MainWindow(args.config)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()