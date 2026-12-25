"""Renders the real EV charger decision templates with stubbed states.

Run inside the HA image so Jinja2 and PyYAML are the ones Home Assistant uses:
docker run --rm -v "$PWD:/repo" ghcr.io/home-assistant/home-assistant:$(cat homeassistant/config/.HA_VERSION) \
    python3 /repo/tests/ev_charging_decision_test.py
"""
import datetime as dt
import pathlib
import sys
from zoneinfo import ZoneInfo

import yaml
from jinja2 import Environment

PACKAGE = pathlib.Path(__file__).resolve().parent.parent / "homeassistant/config/integrations/sensors/ev_charger.yaml"
LISBON = ZoneInfo("Europe/Lisbon")


def at(month, day, hour, minute=0):
    return dt.datetime(2026, month, day, hour, minute, tzinfo=LISBON)


def _find(section, unique_id):
    for block in yaml.safe_load(PACKAGE.read_text())["template"]:
        for item in block.get(section, []):
            if item.get("unique_id") == unique_id:
                return item
    raise AssertionError(f"{section} {unique_id} not found")


def _env(states, now, next_event=None):
    env = Environment()
    env.globals.update(
        now=lambda: now,
        states=lambda entity: states.get(entity, "unknown"),
        is_state=lambda entity, value: states.get(entity) == value,
        has_value=lambda entity: states.get(entity) not in (None, "unknown", "unavailable"),
        state_attr=lambda entity, attr: next_event if (entity, attr) == ("schedule.hotwater_schedule", "next_event") else None,
        as_timestamp=lambda value: value.timestamp(),
    )
    return env


def yield_to_hw(*, now, hw_temp=50.0, hw_override="Auto", hw_wanted="off", holiday="off",
                schedule="off", next_event=None, soc=50.0, winter=55.0, summer=50.0):
    states = {
        "input_select.hot_water_override": hw_override,
        "input_boolean.holiday_mode": holiday,
        "sensor.hot_water_temperature": "unavailable" if hw_temp is None else str(hw_temp),
        "input_number.desired_hot_water_temperature_winter": str(winter),
        "input_number.desired_hot_water_temperature_summer": str(summer),
        "schedule.hotwater_schedule": schedule,
        "sensor.volvo_c40_battery": str(soc),
        "binary_sensor.hot_water_resistance_wanted": hw_wanted,
    }
    sensor = _find("binary_sensor", "ev_yield_to_hot_water")
    return _env(states, now, next_event).from_string(sensor["state"]).render().strip().lower() == "true"


def target(*, mode="Solar", status="plugged_in", volvo_status="idle", cur=10,
           net_now=0.0, net_avg=None, voltage=230.0, yield_hw="off", hw_switch="off"):
    if net_avg is None:
        net_avg = net_now
    states = {
        "sensor.ev_charger_real_status": status,
        "sensor.volvo_c40_charging_status": volvo_status,
        "input_select.ev_charging_mode": mode,
        "sensor.contador_consumo_channel_1_voltage": str(voltage),
        "number.ev_charger_charge_current": str(cur),
        "sensor.contador_consumo_channel_1_power": str(net_now),
        "sensor.grid_power_mean_over_last_3_minutes": str(net_avg),
        "binary_sensor.ev_yield_to_hot_water": yield_hw,
        "switch.resistencia_termoacumulador_switch_0": hw_switch,
    }
    sensor = _find("sensor", "ev_charger_target_current")
    env = _env(states, at(12, 23, 12))
    if env.from_string(sensor["availability"]).render().strip().lower() != "true":
        return None
    return int(env.from_string(sensor["state"]).render().strip())


def apparent_power(power, pf=0.95):
    states = {
        "sensor.contador_consumo_channel_1_power": str(power),
        "sensor.contador_consumo_channel_1_power_factor": str(pf),
    }
    sensor = _find("sensor", "grid_apparent_power")
    return int(_env(states, at(12, 23, 12)).from_string(sensor["state"]).render().strip())


def ev_power(status="charging", cur=13, voltage=235.0):
    states = {
        "sensor.ev_charger_real_status": status,
        "number.ev_charger_charge_current": str(cur),
        "sensor.contador_consumo_channel_1_voltage": str(voltage),
    }
    sensor = _find("sensor", "ev_charger_power")
    return int(_env(states, at(12, 23, 12)).from_string(sensor["state"]).render().strip())


def test_disconnected_and_off():
    assert target(mode="Desligado", status="charging", net_now=-3000) == 0
    assert target(mode="Máximo", status="idle") == 0
    assert target(mode="Máximo", status="charged") == 0
    assert target(mode="Máximo", status="charging", volvo_status="done") == 0


def test_hard_16a_ceiling():
    assert target(mode="Máximo", status="charging", cur=13, net_now=1000) == 16
    assert target(mode="Solar", status="charging", cur=14, net_now=-2000) == 16


def test_solar_start_and_stop():
    assert target(mode="Solar", status="plugged_in", net_now=-1400) == 0
    assert target(mode="Solar", status="plugged_in", net_now=-1500) == 6
    assert target(mode="Solar", status="plugged_in", net_now=-2500) == 10
    assert target(mode="Solar", status="charging", cur=10, net_now=450) == 8
    assert target(mode="Solar", status="charging", cur=6, net_now=350) == 6
    assert target(mode="Solar", status="charging", cur=6, net_now=450) == 0


def test_solar_deadband_and_step_up():
    assert target(mode="Solar", status="charging", cur=10, net_now=-150) == 10
    assert target(mode="Solar", status="charging", cur=10, net_now=150) == 10
    assert target(mode="Solar", status="charging", cur=10, net_now=-300) == 10
    assert target(mode="Solar", status="charging", cur=10, net_now=-350) == 11
    assert target(mode="Solar", status="charging", cur=10, net_now=200) == 9


def test_solar_plus_minimum():
    assert target(mode="Solar + Mínimo", status="plugged_in", net_now=1000) == 6
    assert target(mode="Solar + Mínimo", status="charging", cur=6, net_now=1500) == 6
    assert target(mode="Solar + Mínimo", status="charging", cur=8, net_now=-500) == 9
    assert target(mode="Solar + Mínimo", status="plugged_in", net_now=-2000) == 8


def test_grid_69kva_protection():
    assert target(mode="Máximo", status="charging", cur=16, net_now=5500) == 16
    assert target(mode="Máximo", status="charging", cur=13, net_now=6200) == 11
    assert target(mode="Máximo", status="charging", cur=6, net_now=7000) == 0
    assert target(mode="Solar + Mínimo", status="charging", cur=6, net_now=6500) == 0
    assert target(mode="Solar + Mínimo", status="plugged_in", net_now=5000) == 0


def test_hot_water_priority_reserve():
    assert target(mode="Solar", status="plugged_in", net_now=-2500, yield_hw="on", hw_switch="off") == 0
    assert target(mode="Solar", status="plugged_in", net_now=-2500, yield_hw="on", hw_switch="on") == 10
    assert target(mode="Solar + Mínimo", status="charging", cur=10, net_now=-500, yield_hw="on", hw_switch="off") == 6
    assert target(mode="Máximo", status="charging", cur=10, net_now=1000, yield_hw="on", hw_switch="off") == 16


def test_yield_to_hot_water_windows():
    bath = at(12, 23, 19, 30)
    assert yield_to_hw(now=at(12, 23, 17, 15), hw_temp=50, soc=30, next_event=bath) is True
    assert yield_to_hw(now=at(12, 23, 16, 0), hw_temp=50, soc=30, next_event=bath) is False
    assert yield_to_hw(now=at(12, 23, 16, 0), hw_temp=50, soc=45, next_event=bath) is True
    assert yield_to_hw(now=at(12, 23, 14, 0), hw_temp=50, soc=45, next_event=bath) is False
    assert yield_to_hw(now=at(12, 23, 17, 15), hw_temp=60, soc=60, next_event=bath) is False
    assert yield_to_hw(now=at(12, 23, 17, 15), hw_temp=50, soc=60, hw_override="Desligada", next_event=bath) is False
    assert yield_to_hw(now=at(12, 23, 17, 15), hw_temp=50, soc=60, holiday="on", next_event=bath) is False


def test_apparent_power():
    assert apparent_power(5700, -0.95) == 6000
    assert apparent_power(-1500, -0.95) == 0
    assert apparent_power(3500, 0.5) == 5000


def test_ev_charger_power():
    assert ev_power(status="charging", cur=13, voltage=235.0) == 3055
    assert ev_power(status="plugged_in", cur=13, voltage=235.0) == 0
    assert ev_power(status="idle", cur=13, voltage=235.0) == 0
    assert ev_power(status="paused", cur=13, voltage=235.0) == 0


def real_status(code=101, volvo_conn="connected", volvo_status="idle"):
    states = {
        "number.ev_charger_operating_state": str(code),
        "sensor.volvo_c40_charging_connection_status": volvo_conn,
        "sensor.volvo_c40_charging_status": volvo_status,
    }
    sensor = _find("sensor", "ev_charger_real_status")
    return _env(states, at(12, 23, 12)).from_string(sensor["state"]).render().strip()


def test_real_status_dp101_and_volvo_guard():
    assert real_status(code=101, volvo_conn="connected", volvo_status="idle") == "idle"
    assert real_status(code=100, volvo_conn="connected", volvo_status="idle") == "plugged_in"
    assert real_status(code=100, volvo_conn="disconnected", volvo_status="idle") == "idle"
    assert real_status(code=100, volvo_conn="unavailable", volvo_status="unavailable") == "idle"
    assert real_status(code=200, volvo_conn="connected", volvo_status="idle") == "plugged_in"
    assert real_status(code=300, volvo_conn="connected", volvo_status="charging") == "charging"
    assert real_status(code=400, volvo_conn="connected", volvo_status="error") == "fault"
    # Frozen DP 101 at 300 while Volvo is explicitly disconnected
    assert real_status(code=300, volvo_conn="disconnected", volvo_status="idle") == "idle"
    # Volvo reports done -> charged
    assert real_status(code=300, volvo_conn="connected", volvo_status="done") == "charged"
    # Volvo cloud unavailable -> trust local DP 101
    assert real_status(code=300, volvo_conn="unavailable", volvo_status="unavailable") == "charging"


if __name__ == "__main__":
    tests = [fn for name, fn in sorted(globals().items()) if name.startswith("test_")]
    for fn in tests:
        fn()
    print(f"OK: {len(tests)} tests")
    sys.exit(0)
