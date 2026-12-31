"""
test_app_settings.py — тесты пользовательских настроек приложения (core/app_settings.py).

Проверяет:
  • значения по умолчанию и структуру секций ui / map / connection;
  • отсутствие файла и битый YAML → умолчания (без исключений);
  • нормализацию bool-строк («да», «on», «0», …) и неверной стартовой вкладки;
  • сохранение и обратное чтение (round-trip) с шапкой-комментарием;
  • атомарность (после сохранения не остаётся временных файлов).

Запуск:
    python tools/test_app_settings.py
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.app_settings import (  # noqa: E402
    APP_DEFAULTS, TAB_IDS, app_defaults, load_app_settings,
    normalize_app_settings, save_app_settings,
)


def main():
    d = app_defaults()
    assert set(d.keys()) == {"ui", "map", "connection"}, d.keys()
    assert d["ui"]["start_tab"] == "map"
    assert d["ui"]["show_hints"] is True
    assert d["connection"]["autoconnect"] is False
    assert d["connection"]["auto_record"] is True
    # копия, а не ссылка на константу
    d["ui"]["show_hints"] = False
    assert APP_DEFAULTS["ui"]["show_hints"] is True
    print("умолчания и копия: OK")

    # отсутствие файла
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "nope" / "app.yaml"
        assert load_app_settings(p) == app_defaults()
        print("отсутствующий файл → умолчания: OK")

        # битый YAML
        p.parent.mkdir(parents=True)
        p.write_text("ui: [не: закрыто", encoding="utf-8")
        assert load_app_settings(p) == app_defaults()
        p.write_text("- просто список\n", encoding="utf-8")
        assert load_app_settings(p) == app_defaults()
        print("битый YAML → умолчания: OK")

    # нормализация
    n = normalize_app_settings({
        "ui": {"start_tab": "Миссия", "show_hints": "нет", "toasts": "on", "confirm_exit": 0},
        "map": {"show_legend": "off", "show_trails": "да", "auto_fit": "1"},
        "connection": {"autoconnect": "true", "auto_record": "выкл"},
        "лишняя": {"секция": 1},
    })
    assert n["ui"]["start_tab"] == "mission", n["ui"]
    assert n["ui"]["show_hints"] is False
    assert n["ui"]["toasts"] is True
    assert n["ui"]["confirm_exit"] is False
    assert n["map"]["show_legend"] is False
    assert n["map"]["show_trails"] is True
    assert n["map"]["auto_fit"] is True
    assert n["connection"]["autoconnect"] is True
    assert n["connection"]["auto_record"] is False
    assert "лишняя" not in n
    assert normalize_app_settings(None) == app_defaults()
    assert normalize_app_settings({"ui": {"start_tab": "bogus"}})["ui"]["start_tab"] == "map"
    for t in TAB_IDS:
        assert normalize_app_settings({"ui": {"start_tab": t}})["ui"]["start_tab"] == t
    print("нормализация: OK")

    # round-trip + шапка + атомарность
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "sub" / "app.yaml"
        cfg = app_defaults()
        cfg["ui"]["start_tab"] = "flow"
        cfg["ui"]["show_hints"] = False
        cfg["map"]["show_legend"] = False
        cfg["connection"]["autoconnect"] = True
        out = save_app_settings(cfg, p)
        assert out == p and p.exists()
        text = p.read_text(encoding="utf-8")
        assert text.startswith("# overswarmed"), text[:60]
        loaded = load_app_settings(p)
        assert loaded == normalize_app_settings(cfg), loaded
        leftovers = [x.name for x in p.parent.iterdir() if x.name != "app.yaml"]
        assert not leftovers, leftovers
        # повторное сохранение поверх
        cfg["ui"]["start_tab"] = "drone"
        save_app_settings(cfg, p)
        assert load_app_settings(p)["ui"]["start_tab"] == "drone"
        print("сохранение / чтение / атомарность: OK")

    print("\n=== Настройки приложения: все проверки пройдены ===")


if __name__ == "__main__":
    main()
