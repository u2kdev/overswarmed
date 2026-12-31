"""
test_config_store.py — тесты конфигурации станции (core/config_store.py).

Проверяет:
  • разбор и сборку строк подключения (tcp / udpin / udpout / udp / serial);
  • нормализацию конфига (умолчания, роли, типы, базовая локация);
  • валидацию (ошибки координат, ролей, sysid, имён, подключений, безопасности);
  • сохранение с шапкой-комментарием, round-trip и атомарность;
  • загрузку реального config/swarm.yaml.

Запуск (симулятор не нужен):
    python tools/test_config_store.py
"""
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config_store import (  # noqa: E402
    ConfigError, DEFAULT_CONFIG_PATH, config_to_yaml, default_config,
    format_endpoint, is_serial_endpoint, load_config, normalize_config,
    parse_endpoint, read_header, save_config, validate_config,
)


def test_endpoints():
    ep = parse_endpoint("tcp:127.0.0.1:14551")
    assert ep == {"scheme": "tcp", "raw": "tcp:127.0.0.1:14551",
                  "host": "127.0.0.1", "port": 14551, "baud": None}, ep
    assert parse_endpoint("udpin:0.0.0.0:14550")["scheme"] == "udpin"
    assert parse_endpoint("udpout:192.168.1.10:14550")["scheme"] == "udpout"
    assert parse_endpoint("udp:127.0.0.1:14540")["scheme"] == "udp"
    ep = parse_endpoint("COM7:115200")
    assert ep["scheme"] == "serial" and ep["host"] == "COM7" and ep["baud"] == 115200
    ep = parse_endpoint("/dev/ttyUSB0:57600")
    assert ep["scheme"] == "serial" and ep["baud"] == 57600
    for bad in ("", "tcp:127.0.0.1", "tcp:127.0.0.1:99999", "COM7:50",
                "http://host:80", "COM7", "tcp:127.0.0.1:abc"):
        try:
            parse_endpoint(bad)
        except ConfigError:
            pass
        else:
            raise AssertionError(f"ожидалась ошибка для «{bad}»")
    assert is_serial_endpoint("COM3:57600")
    assert is_serial_endpoint("/dev/ttyACM0:115200")
    assert not is_serial_endpoint("tcp:127.0.0.1:14551")
    assert not is_serial_endpoint("мусор")

    assert format_endpoint("tcp", "127.0.0.1", 14551) == "tcp:127.0.0.1:14551"
    assert format_endpoint("udp", "0.0.0.0", 14550) == "udpin:0.0.0.0:14550"
    assert format_endpoint("udpout", "10.0.0.5", 14550) == "udpout:10.0.0.5:14550"
    assert format_endpoint("serial", "COM7", None, 115200) == "COM7:115200"
    assert format_endpoint("tcp", "127.0.0.1", "14552") == "tcp:127.0.0.1:14552"
    print("строки подключения (parse/format/serial): OK")


def test_normalize():
    cfg = normalize_config({})
    assert cfg["station"]["home_lat"] == 50.0
    assert cfg["station"]["home_lon"] == 30.0
    assert cfg["station"]["tile_provider"] == "Esri — спутник"
    assert cfg["defaults"]["takeoff_altitude_m"] == 10.0
    assert cfg["defaults"]["formation"] == "wedge"
    assert cfg["safety"]["battery_warn_pct"] == 30.0
    assert cfg["safety"]["require_confirm"] is True
    assert cfg["drones"] == []

    raw = {
        "station": {"home_lat": "51.5", "home_lon": "0.12", "tile_provider": "OSM — карта"},
        "defaults": {"takeoff_altitude_m": "12,5", "formation": "circle"},
        "safety": {"require_confirm": "нет", "gps_min_sats": "8.0",
                   "failsafe_action": "RTL", "geofence_enabled": 1},
        "drones": [
            {"name": "alpha", "sysid": "3", "connection": "tcp:127.0.0.1:14553",
             "role": "follower", "home": [50.1, "30.2"], "home_alt_m": "150"},
            {"name": "beta", "connection": "COM5:57600", "role": "leader"},
            {"name": "gamma", "role": "leader"},   # второй лидер → follower
            {"name": "delta", "role": "бог"},
            "мусор",
        ],
    }
    c = normalize_config(raw)
    # "12,5" не число → подставляется умолчание, целое "12" → 12.0
    assert c["defaults"]["takeoff_altitude_m"] == 10.0
    assert c["defaults"]["formation"] == "circle"
    assert c["safety"]["require_confirm"] is False
    assert c["safety"]["gps_min_sats"] == 8
    assert c["safety"]["failsafe_action"] == "rtl"
    assert c["safety"]["geofence_enabled"] is True
    assert len(c["drones"]) == 4, c["drones"]
    a, b, g, d = c["drones"]
    # порядок сохранён, первый без роли становится лидером (leader_assigned)
    assert a["name"] == "alpha" and a["sysid"] == 3 and a["role"] == "follower"
    assert a["home"] == [50.1, 30.2] and a["home_alt_m"] == 150.0
    assert b["role"] == "leader" and b["sysid"] == 2
    assert g["role"] == "follower"
    assert d["role"] == "бог"   # неизвестная роль не маскируется — её поймает validate
    assert normalize_config(None) == default_config()

    # без ролей первый становится лидером, остальные ведомыми
    c2 = normalize_config({"drones": [{"name": "a"}, {"name": "b"}]})
    assert [x["role"] for x in c2["drones"]] == ["leader", "follower"]
    print("нормализация конфига: OK")


def test_validate():
    cfg = normalize_config({})
    assert validate_config(cfg) == []

    # ошибки станции и параметров
    c = normalize_config(cfg)
    c["station"]["home_lat"] = 120.0
    c["station"]["home_lon"] = -200.0
    c["station"]["tile_provider"] = "Неизвестный"
    c["defaults"]["takeoff_altitude_m"] = 0.0
    c["defaults"]["formation"] = "star"
    c["defaults"]["rtl_altitude_m"] = 1000.0
    errs = validate_config(c)
    text = "\n".join(errs)
    assert "широта HOME" in text and "долгота HOME" in text
    assert "провайдер тайлов" in text
    assert "высота взлёта" in text
    assert "неизвестная формация" in text
    assert "высота RTL" in text

    # ошибки безопасности
    c = normalize_config(cfg)
    c["safety"].update({"battery_warn_pct": 20.0, "battery_critical_pct": 30.0,
                        "failsafe_action": "fly", "emergency_action": "none",
                        "gps_loss_grace_s": -1.0, "gps_min_sats": 2,
                        "geofence_radius_m": 5.0})
    errs = validate_config(c)
    text = "\n".join(errs)
    assert "критический заряд" in text
    assert "действие failsafe" in text and "действие E-STOP" in text
    assert "пауза потери GPS" in text
    assert "минимум спутников" in text
    assert "радиус геозоны" in text

    # ошибки дронов
    c = normalize_config(cfg)
    c["drones"] = [
        {"name": "a", "sysid": 1, "connection": "tcp:127.0.0.1:14551", "role": "leader",
         "home": [95.0, 30.0], "home_alt_m": 10000.0},
        {"name": "a", "sysid": 2, "connection": "tcp:127.0.0.1:14552", "role": "follower"},
        {"name": "a b!", "sysid": 1, "connection": "что-то", "role": "boss"},
        {"name": "", "sysid": 300, "connection": "tcp:127.0.0.1:14553", "role": "leader"},
    ]
    errs = validate_config(c)
    text = "\n".join(errs)
    assert "имя встречается дважды" in text
    assert "недопустимые символы" in text
    assert "sysid" in text and "уже занят" in text
    assert "строк" in text and "не распознана" in text or "не распознана" in text
    assert "роль должна быть" in text
    assert "базовая локация" in text
    assert "высота базы" in text
    assert "лидер" in text

    assert validate_config("не словарь")
    assert validate_config({"drones": "не список"})
    print("валидация конфига: OK")


def test_save_load_roundtrip():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "sub" / "swarm.yaml"
        p.parent.mkdir(parents=True)
        header = ("# Шапка конфигурации станции\n"
                  "# вторая строка шапки\n\n")
        p.write_text(header + config_to_yaml(default_config(), ""), encoding="utf-8")
        assert read_header(p) == header

        cfg = load_config(p)
        assert cfg["station"]["home_lat"] == 50.0
        cfg["station"].update({"home_lat": 49.5, "home_lon": 31.25,
                               "tile_provider": "Google — гибрид"})
        cfg["defaults"].update({"takeoff_altitude_m": 15.0, "formation": "line",
                                "spacing_m": 4.5})
        cfg["safety"].update({"failsafe_action": "land", "geofence_enabled": True,
                              "geofence_radius_m": 120.0, "custom_flag": "x"})
        cfg["drones"] = [{
            "name": "Ведущий 1", "sysid": 1, "connection": "tcp:127.0.0.1:14551",
            "role": "leader", "home": [49.5, 31.25], "home_alt_m": 165.5,
            "home_label": "Стартовая площадка",
        }, {
            "name": "Ведомый", "sysid": 2, "connection": "COM5:57600",
            "role": "follower", "home": None, "home_alt_m": None, "home_label": "",
        }]
        save_config(p, cfg)
        text = p.read_text(encoding="utf-8")
        assert text.startswith(header), "шапка должна сохраниться дословно"
        leftovers = [x.name for x in p.parent.iterdir() if x.name != "swarm.yaml"]
        assert not leftovers, leftovers

        back = load_config(p)
        assert back["station"] == cfg["station"]
        assert back["defaults"] == cfg["defaults"]
        assert back["safety"]["failsafe_action"] == "land"
        assert "custom_flag" not in back["safety"]
        assert back["drones"][0]["home"] == [49.5, 31.25]
        assert back["drones"][0]["home_alt_m"] == 165.5
        assert back["drones"][0]["home_label"] == "Стартовая площадка"
        assert back["drones"][1]["home"] is None
        assert back["drones"][1]["home_alt_m"] is None
        assert validate_config(back) == []

        # без шапки файл начинается сразу с ключа
        p2 = Path(td) / "noheader.yaml"
        save_config(p2, cfg, keep_header=False)
        assert not p2.read_text(encoding="utf-8").startswith("#")
        assert load_config(p2)["drones"][0]["name"] == "Ведущий 1"

        # ошибки: невалидный конфиг не пишется, отсутствующий файл, битый YAML
        bad = normalize_config(cfg)
        bad["station"]["home_lat"] = 999.0
        before = p.read_bytes()
        try:
            save_config(p, bad)
        except ConfigError as e:
            assert "широта HOME" in str(e)
        else:
            raise AssertionError("save_config должен бросить ConfigError")
        assert p.read_bytes() == before, "файл не должен меняться при ошибке"

        try:
            load_config(Path(td) / "nope.yaml")
        except ConfigError:
            pass
        else:
            raise AssertionError("нет файла — ожидалась ConfigError")
        broken = Path(td) / "broken.yaml"
        broken.write_text("station: [не закрыто\n", encoding="utf-8")
        try:
            load_config(broken)
        except ConfigError as e:
            assert "YAML" in str(e)
        else:
            raise AssertionError("битый YAML — ожидалась ConfigError")
        empty = Path(td) / "empty.yaml"
        empty.write_text("", encoding="utf-8")
        assert load_config(empty) == default_config()
    print("сохранение / загрузка / шапка / атомарность: OK")


def test_real_config():
    cfg = load_config(DEFAULT_CONFIG_PATH)
    assert len(cfg["drones"]) >= 2
    conns = [d["connection"] for d in cfg["drones"]]
    assert all(c.startswith("tcp:127.0.0.1:") for c in conns), conns
    roles = [d["role"] for d in cfg["drones"]]
    assert roles.count("leader") == 1, roles
    assert validate_config(cfg) == []
    # реальный YAML — словарь с шапкой; станция/безопасность добираются из умолчаний
    raw = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict) and "drones" in raw
    assert cfg["station"]["home_lat"] == 50.0
    assert cfg["safety"]["failsafe_action"] == "rtl"
    print(f"config/swarm.yaml: OK ({len(cfg['drones'])} дрона)")


def main():
    test_endpoints()
    test_normalize()
    test_validate()
    test_save_load_roundtrip()
    test_real_config()
    print("\n=== config_store: все проверки пройдены ===")


if __name__ == "__main__":
    main()
