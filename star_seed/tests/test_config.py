"""The config: defaults, custom files, what's refused, and what it changes."""

from __future__ import annotations

import json
import math
import time
from dataclasses import fields
from pathlib import Path

import pytest

from star_seed import __main__ as cli
from star_seed.bots import build_levels
from star_seed.config import (
    BOTS,
    DEFAULT_CONFIG,
    IN_USE,
    MOTION,
    PATHS,
    RULES,
    SHARED,
    WORLD,
    ConfigError,
    GameConfig,
    config_of_data,
    default_data,
    install_config,
    load_config,
    merged,
    shared_hash,
    use_config_file,
)
from star_seed.economy import level_cost, level_power
from star_seed.fractal import finest_level
from star_seed.motion import lifts
from star_seed.store import (
    Recipe,
    StoreError,
    open_store,
    recipe_id,
    replay_stores,
)
from star_seed.world import BLOOM, CRYSTAL, STONE, WorldSpec


@pytest.fixture(autouse=True)
def defaults_after():
    """Each test leaves the defaults in use."""
    yield
    use_config_file(None)


def write_config(tmp_path: Path, data: dict | str) -> Path:
    path = tmp_path / "custom.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


# region defaults


def test_the_defaults_are_the_games_numbers():
    config = load_config()
    assert config.rules.reach == 2.5
    assert config.paths.plan_budget == 800
    assert config.motion.bot_radius == 0.42
    assert config.economy.tower_goal == 12
    assert config.plans.strategy_of["player-2"] == "drills"
    assert config.runtime.ticks_per_second == 10


def test_the_sections_in_use_are_the_defaults():
    assert RULES is IN_USE.rules and PATHS is IN_USE.paths
    assert IN_USE == load_config()


def test_every_default_setting_is_read_into_a_field():
    data = default_data()
    for section in fields(GameConfig):
        names = {f.name for f in fields(getattr(IN_USE, section.name))}
        assert set(data[section.name]) - {"_about"} == names


def test_derived_values_follow_the_defaults():
    assert lifts() == (0.25, 0.5, 0.75, 1.0)
    assert build_levels()[:3] == (0, -1, 1) and len(build_levels()) == 19
    assert finest_level(CRYSTAL) == 2 and finest_level(BLOOM) == 1
    assert finest_level(STONE) == 0
    assert level_cost(0) == {"segment": 1, "crystal": 10}
    assert level_cost(6) == {"segment": 3, "crystal": 34}
    assert level_power(3) == 70


def test_a_spec_takes_its_size_from_the_config():
    assert WorldSpec(7) == WorldSpec(7, 64, 32, 64, 9)


# endregion
# region custom files


def test_a_custom_file_changes_only_what_it_holds(tmp_path):
    path = write_config(tmp_path, {"paths": {"plan_budget": 50}})
    config = load_config(path)
    assert config.paths.plan_budget == 50
    assert config.paths.greed == 1.5
    assert config.rules == load_config().rules


def test_nested_objects_merge_key_by_key(tmp_path):
    path = write_config(tmp_path, {"world": {"terrain": {"ridges": 30}}})
    config = load_config(path)
    assert config.world.terrain.ridges == 30.0
    assert config.world.terrain.hills == 5.0


def test_a_custom_strategy_may_be_added(tmp_path):
    custom = {"plans": {"strategies": {"rush": "bots:2 factory:1 tower"}}}
    config = load_config(write_config(tmp_path, custom))
    assert config.plans.strategies["rush"] == "bots:2 factory:1 tower"
    assert "grid" in config.plans.strategies


def test_installing_changes_the_sections_in_place(tmp_path):
    before = RULES
    use_config_file(write_config(tmp_path, {"rules": {"reach": 3.0}}))
    assert RULES is before and RULES.reach == 3.0
    use_config_file(None)
    assert RULES.reach == 2.5


def test_installing_reaches_the_derived_values(tmp_path):
    custom = {"motion": {"climb": 0.8}, "economy": {"line_reach": 4.0}}
    use_config_file(write_config(tmp_path, custom))
    assert lifts() == pytest.approx((0.2, 0.4, 0.6, 0.8))
    assert build_levels() == (0, -1, 1, -2, 2, -3, 3)
    assert MOTION.climb == 0.8


def test_installing_copies_so_the_config_given_stays_apart():
    config = load_config()
    install_config(config)
    BOTS.build_ring = (1, 2)
    assert config.bots.build_ring == (2, 6)


# endregion
# region refused


@pytest.mark.parametrize(
    "custom, says",
    [
        ({"paths": {"plan_budjet": 5}}, "plan_budjet: not a setting"),
        ({"sound": {}}, "sound: not a setting"),
        ({"world": {"terrain": {"cliffs": 1}}}, "cliffs: not a setting"),
        ({"economy": {"buildings": {"farm": {}}}}, "farm: not a setting"),
        ({"paths": {"plan_budget": "lots"}}, "a whole number"),
        ({"paths": {"plan_budget": 1.5}}, "a whole number"),
        ({"paths": {"plan_budget": True}}, "a whole number"),
        ({"rules": {"reach": None}}, "a number"),
        ({"rules": {"reach": [1]}}, "a number"),
        ({"bots": {"build_ring": [2]}}, "2 items, not 1"),
        ({"bots": {"build_ring": 3}}, "a list"),
        ({"paths": 4}, "an object"),
        ({"plans": {"default_strategy": 3}}, "text"),
        ({"plans": {"default_strategy": "nope"}}, "default_strategy is one of"),
        ({"controls": {"ship_speed": 2.0}}, "ship_move"),
        ({"bots": {"bot_speed": 1.0}}, "bot_move"),
        ({"motion": {"bot_radius": 0.5}}, "radii"),
        ({"motion": {"bot_radius": -0.1}}, "radii"),
        ({"breaking": {"rock_level": 3}}, "break levels"),
        ({"economy": {"max_bots": 0}}, "a bot at least"),
        ({"runtime": {"ticks_per_second": 0}}, "at least 1"),
        ({"world": {"settle_band": [2, -2]}}, "settle_band"),
        ({"plans": {"players": 0}}, "players is at least 1"),
        ({"plans": {"players": 1.5}}, "a whole number"),
        ({"plans": {"strategy_of": {"player-3": "nope"}}}, "strategy_of names only"),
        ({"runtime": {"first_port": 65534}}, "a port for you and each player"),
        ({"runtime": {"first_port": 0}}, "a port for you and each player"),
    ],
)
def test_a_bad_setting_is_refused_with_where_it_is(tmp_path, custom, says):
    with pytest.raises(ConfigError, match=says):
        load_config(write_config(tmp_path, custom))


def test_a_nan_is_not_a_number():
    data = default_data()
    data["rules"]["reach"] = math.nan
    with pytest.raises(ConfigError, match="a number"):
        config_of_data(data)


def test_a_missing_setting_is_refused():
    data = default_data()
    del data["paths"]["greed"]
    with pytest.raises(ConfigError, match="missing \\['greed'\\]"):
        config_of_data(data)


def test_a_malformed_or_missing_file_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="custom.json"):
        load_config(write_config(tmp_path, "{not json"))
    with pytest.raises(ConfigError, match="nowhere.json"):
        load_config(tmp_path / "nowhere.json")
    with pytest.raises(ConfigError, match="an object"):
        load_config(write_config(tmp_path, "[1, 2]"))


def test_a_refused_config_changes_nothing(tmp_path):
    with pytest.raises(ConfigError):
        use_config_file(write_config(tmp_path, {"rules": {"reach": "far"}}))
    assert RULES.reach == 2.5


def test_merging_replaces_lists_whole():
    base = {"a": [1, 2, 3], "b": {"c": 1}}
    assert merged(base, {"a": [9]}, "x") == {"a": [9], "b": {"c": 1}}
    assert base == {"a": [1, 2, 3], "b": {"c": 1}}


def test_about_notes_may_be_anywhere(tmp_path):
    custom = {"_about": "mine", "paths": {"_about": "faster", "plan_budget": 9}}
    assert load_config(write_config(tmp_path, custom)).paths.plan_budget == 9


# endregion
# region shared numbers


def test_only_shared_sections_change_the_hash(tmp_path):
    plain = shared_hash()
    for section, change in [
        ("bots", {"sight": 3.0}),
        ("paths", {"greed": 2.0}),
        ("runtime", {"sync_every": 9}),
        ("controls", {"ray_step": 0.2}),
    ]:
        config = load_config(write_config(tmp_path, {section: change}))
        assert shared_hash(config) == plain, section
    for section, change in [
        ("world", {"worm_steps": 10}),
        ("rules", {"reach": 2.0}),
        ("motion", {"fall": 0.25}),
        ("economy", {"tower_goal": 5}),
        ("breaking", {"bloom_level": 2}),
    ]:
        config = load_config(write_config(tmp_path, {section: change}))
        assert shared_hash(config) != plain, section
    assert set(SHARED) == {"world", "breaking", "motion", "economy", "rules"}


def test_other_shared_numbers_make_another_store(tmp_path):
    plain = Recipe("you", WorldSpec(7), True)
    use_config_file(write_config(tmp_path, {"rules": {"reach": 2.0}}))
    other = Recipe("you", WorldSpec(7), True)
    assert plain.numbers != other.numbers
    assert recipe_id(plain) != recipe_id(other)


def test_a_store_replays_only_under_its_own_numbers(tmp_path):
    small = WorldSpec(7, width=16, height=12, depth=16, sea_level=4)
    store = tmp_path / "store"
    open_store(store, Recipe("you", small, True))
    replay_stores([store])
    use_config_file(write_config(tmp_path, {"economy": {"tower_goal": 3}}))
    with pytest.raises(StoreError, match="other shared numbers"):
        replay_stores([store])


def test_another_peers_brains_keep_the_same_store(tmp_path):
    plain = Recipe("you", WorldSpec(7), True)
    use_config_file(write_config(tmp_path, {"paths": {"plan_budget": 9}}))
    assert recipe_id(Recipe("you", WorldSpec(7), True)) == recipe_id(plain)


# endregion
# region command line


def test_the_command_line_refuses_a_bad_config(tmp_path, capsys):
    path = write_config(tmp_path, {"rules": {"raech": 1}})
    assert cli.main(["headless", "--ticks", "0", "--config", str(path)]) == 1
    assert "raech: not a setting" in capsys.readouterr().err


def test_the_command_line_puts_a_config_in_use(tmp_path):
    path = write_config(tmp_path, {"world": {"width": 16, "depth": 16}})
    assert cli.main(["headless", "--ticks", "0", "--config", str(path)]) == 0
    assert WORLD.width == 16 and WorldSpec(1).width == 16


def test_the_players_follow_the_config(tmp_path):
    from star_seed.session import peer_names, player_names, strategy_for

    assert player_names() == ("player-1", "player-2")
    use_config_file(write_config(tmp_path, {"plans": {"players": 4}}))
    assert player_names() == ("player-1", "player-2", "player-3", "player-4")
    assert peer_names()[0] == "you" and len(peer_names()) == 5
    assert strategy_for("player-1") == "couriers"
    assert strategy_for("player-4") == "grid"  # not named: the default


def test_a_session_has_a_peer_for_you_and_each_player(tmp_path):
    from star_seed.session import start_session, step_session

    custom = {"plans": {"players": 3}, "world": {"width": 32, "depth": 32}}
    use_config_file(write_config(tmp_path, custom))
    session = start_session(WorldSpec(3))
    assert list(session.peers) == ["you", "player-1", "player-2", "player-3"]
    for _ in range(5):
        step_session(session)
    hashes = {peer.ledger.hash() for peer in session.peers.values()}
    assert len(hashes) == 1


def test_play_starts_nothing_when_a_port_is_taken(tmp_path, capsys, monkeypatch):
    import socket
    import subprocess

    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(a))
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        path = write_config(tmp_path, {"runtime": {"first_port": port - 1}})
        assert cli.main(["play", "--config", str(path)]) == 1
    assert started == []
    err = capsys.readouterr().err
    assert f"port {port} in use" in err and "another star_seed" in err


def test_a_peer_on_a_taken_port_says_so(capsys):
    import socket

    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        with pytest.raises(SystemExit):
            cli.main(["peer", "you", "--port", str(port)])
    assert f"port {port} in use" in capsys.readouterr().err


def test_free_and_taken_ports():
    import socket

    from star_seed.process import is_port_free, ports_in_use

    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        assert not is_port_free(port)
        assert ports_in_use([port]) == [port]
    assert is_port_free(port)
    assert ports_in_use([]) == []


def test_every_action_takes_a_config():
    parser = cli.build_parser()
    for argv in (
        ["play"],
        ["peer", "you", "--port", "1"],
        ["headless"],
        ["replay", "a"],
    ):
        assert parser.parse_args([*argv, "--config", "c.json"]).config == Path("c.json")


# endregion
# region performance


@pytest.mark.performance
def test_loading_the_config_is_quick():
    start = time.perf_counter()
    for _ in range(100):
        load_config()
    each = (time.perf_counter() - start) / 100
    print(f"\n  a config loads in {each * 1000:.2f} ms")
    assert each < 0.05
    assert DEFAULT_CONFIG.exists()


# endregion
