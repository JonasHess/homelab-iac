#!/usr/bin/env python3
"""Zigbee light watcher.

Polls the real on/off state of every Zigbee2MQTT light and compares it with the
state the light was last commanded to. A difference ("ghost light") is exported
as a Prometheus metric and logged as a JSON event.

Why polling: most lights neither report their state nor acknowledge group
commands. After a group command Zigbee2MQTT publishes every member's state
optimistically, so Home Assistant shows what was sent, not what happened. Only an
explicit read (`<base>/<light>/get`) returns the bulb's real state.

Message classification (Zigbee2MQTT publishes a read answer, an optimistic group
copy and a direct command on the same topic):
  * group command: a group publish accompanied, within ADJACENT_S, by optimistic
    copies of its members: publishes of at least two distinct members (one for
    single-member groups) that are not read answers. A group publish without those
    copies is a state Zigbee2MQTT derived from one member's change (a read answer, a
    report, or a direct command, which Zigbee2MQTT may publish twice) and is ignored. Zigbee2MQTT also
    publishes, in the same burst, every other group sharing the commanded members, with
    the same copies as neighbours; when a group of the burst got a `<base>/<group>/set`
    within SET_WINDOW_S, the groups without one are taken for such derived states. A
    /set whose state differs from the group publish (a superset switched OFF seconds
    before one of its subsets is switched ON) does not count as one.
    A burst with no /set at all (Zigbee2MQTT frontend) counts every group in it.
  * optimistic copy: a light publish within ADJACENT_S of a group command it is a
    member of. Ignored; the group command already set the commanded state.
  * read answer: a light publish while a read of that light is pending.
  * direct command: a light publish within SET_WINDOW_S after a `<base>/<light>/set`
    (e.g. Home Assistant controlling the single bulb). Zigbee2MQTT publishes it once
    the bulb acknowledged, so it can lag the /set by its request timeout.
  * device report: any other light publish, i.e. a message the bulb sent by itself
    (e.g. a spontaneous attribute report after a reset). Judged like a read answer,
    but only REPORT_WINDOW_S after arrival: a bulb with onOff reporting answers a
    group command before Zigbee2MQTT publishes the group, and the wait lets that
    group command be classified first, so the report confirms it instead of
    contradicting the previous command.
    Commands sent through the Zigbee2MQTT frontend bypass MQTT /set and are
    therefore taken for device reports: they raise a mismatch until the next command.
Messages are therefore classified only ADJACENT_S after arrival, once their
neighbours are known. A real group command that coincides with a member's read
answer can be misread as derived; the next command or read corrects the state.

Only stdlib at import time so the tracker can be tested without paho-mqtt or
prometheus_client.
"""

import json
import logging
import os
import queue
import re
import sys
import time

ADJACENT_S = 0.3
# Exceeds Zigbee2MQTT's request timeout (15 s on the Ember adapter), after which a
# /set publishes nothing.
SET_WINDOW_S = 20.0
# Exceeds the gap between a bulb's report and Zigbee2MQTT's publish of the group
# command it answers (about 0.5 s observed).
REPORT_WINDOW_S = 2.0


class BulbState:
    def __init__(self, name):
        self.name = name
        self.commanded = None
        self.commanded_at = None
        self.command_source = None
        self.command_seq = 0
        self.verified_seq = None
        self.actual = None
        self.actual_at = None
        self.mismatch_since = None
        self.mismatch_kind = None
        self.pending_read_since = None
        self.read_snapshot = None
        self.last_set_at = None
        self.auto_off_sent = False


class Tracker:
    """Pure state machine. All times are epoch seconds passed in by the caller.

    `sink` receives metric updates and events; see MetricsSink for the contract.
    Single-threaded: call every method from the same thread.
    """

    # read_timeout_s must exceed Zigbee2MQTT's own request timeout (15 s on the Ember
    # adapter): an answer arriving after it would be taken for a direct command and could
    # hide a ghost light.
    #
    # Auto-off (disabled unless both auto_off_s and turn_off are given): a light that is
    # ON although commanded OFF, for at least auto_off_s, is switched off once via
    # turn_off(name) when it is a lone ghost, i.e. every other member of its groups was
    # observed OFF after the mismatch began. A whole group coming on together (a wall
    # switch restoring power) is therefore left alone, and so is a light without group
    # siblings, since nothing tells its ghost apart from a deliberate power-on. The cost:
    # a single light switched on via the Zigbee2MQTT frontend (no MQTT /set) looks like a
    # lone ghost and is switched off again. The light stays on for the longer of auto_off_s
    # and the time until all siblings were re-read; an auto_off_s above the poll interval
    # adds one more read of the light itself, which ends a mismatch caused by a misread
    # before anything is switched.
    def __init__(self, sink, settle_s=3.0, read_timeout_s=30.0, adjacent_s=ADJACENT_S,
                 set_window_s=SET_WINDOW_S, report_window_s=REPORT_WINDOW_S,
                 auto_off_s=None, turn_off=None):
        self.sink = sink
        self.settle_s = settle_s
        self.read_timeout_s = read_timeout_s
        self.adjacent_s = adjacent_s
        self.set_window_s = set_window_s
        self.report_window_s = report_window_s
        self.auto_off_s = auto_off_s
        self.turn_off = turn_off
        self.bulbs = {}
        self.groups = {}
        self.bulb_groups = {}
        self._raw_groups = {}
        self._group_set_at = {}
        self._items = []

    # --- topology -----------------------------------------------------------

    def set_lights(self, names):
        """Replaces the watched set. A renamed light is a removal plus an addition, so its
        history (commanded state, metric series) restarts under the new name."""
        names = set(names)
        for name in [n for n in self.bulbs if n not in names]:
            del self.bulbs[name]
            self.sink.light_removed(name)
        for name in names:
            if name not in self.bulbs:
                self.bulbs[name] = BulbState(name)
        self.set_groups(self._raw_groups)

    def set_groups(self, groups):
        """groups: {group_name: [member light names]}; non-light members are dropped."""
        self._raw_groups = groups
        self.groups = {g: [m for m in members if m in self.bulbs] for g, members in groups.items()}
        self.groups = {g: m for g, m in self.groups.items() if m}
        self.bulb_groups = {}
        for g, members in self.groups.items():
            for m in members:
                self.bulb_groups.setdefault(m, []).append(g)
        self._publish_info()

    def _publish_info(self):
        for name in self.bulbs:
            self.sink.light_info(name, ",".join(sorted(self.bulb_groups.get(name, []))))

    # --- input --------------------------------------------------------------

    def on_message(self, name, payload, now):
        """A publish on `<base>/<name>`. Classified later by process()."""
        if not isinstance(payload, dict) or payload.get("state") not in ("ON", "OFF"):
            return
        if name in self.bulbs:
            bulb = self.bulbs[name]
            pending = bulb.pending_read_since is not None
            after_set = bulb.last_set_at is not None and now - bulb.last_set_at <= self.set_window_s
            delay = self.adjacent_s if pending or after_set else self.report_window_s
            self._items.append({"ts": now, "ready_at": now + delay, "kind": "bulb", "name": name,
                                "payload": payload, "pending": pending, "after_set": after_set,
                                "done": False})
        elif name in self.groups:
            self._items.append({"ts": now, "ready_at": now + self.adjacent_s, "kind": "group",
                                "name": name, "payload": payload, "pending": False, "done": False})

    def on_set(self, name, now, state=None):
        """A publish on `<base>/<name>/set`, i.e. someone commanding the light or group.
        state: "ON"/"OFF" from the payload, None when the payload sets no state."""
        if name in self.bulbs:
            self.bulbs[name].last_set_at = now
        elif name in self.groups:
            self._group_set_at[name] = (now, state)

    def on_announce(self, name, now):
        """Returns True when the announced device is a watched light (caller should read it)."""
        self.sink.announce(name)
        self.sink.event("announce", device=name)
        return name in self.bulbs

    def begin_read(self, name, now):
        bulb = self.bulbs[name]
        bulb.pending_read_since = now
        bulb.read_snapshot = (bulb.command_seq, bulb.commanded_at)

    # --- periodic -----------------------------------------------------------

    def process(self, now):
        """Classify buffered messages whose neighbourhood is complete; expire reads."""
        self._items.sort(key=lambda i: (i["ready_at"], i["ts"]))
        for item in self._items:
            if not item["done"] and now >= item["ready_at"]:
                if item["kind"] == "group":
                    self._process_group(item)
                else:
                    self._process_bulb(item)
                item["done"] = True
        # Done items stay a little longer: later items still look them up as neighbours.
        horizon = now - self.report_window_s - 3 * self.adjacent_s
        self._items = [i for i in self._items if not i["done"] or i["ts"] >= horizon]
        self._expire_reads(now)
        self._auto_off(now)

    def _expire_reads(self, now):
        for bulb in self.bulbs.values():
            if bulb.pending_read_since is not None and now - bulb.pending_read_since > self.read_timeout_s:
                bulb.pending_read_since = None
                self.sink.read_failed(bulb.name)
                self.sink.event("read_timeout", bulb=bulb.name)

    def _auto_off(self, now):
        if self.auto_off_s is None or self.turn_off is None:
            return
        for bulb in self.bulbs.values():
            if (bulb.mismatch_since is None or bulb.auto_off_sent or not bulb.actual
                    or bulb.commanded or now - bulb.mismatch_since < self.auto_off_s
                    or not self._is_lone(bulb)):
                continue
            bulb.auto_off_sent = True
            self.turn_off(bulb.name)
            self.sink.auto_off(bulb.name)
            self.sink.event("auto_off", bulb=bulb.name, kind=bulb.mismatch_kind,
                            mismatch_age_s=round(now - bulb.mismatch_since, 1))

    def _is_lone(self, bulb):
        siblings = {m for g in self.bulb_groups.get(bulb.name, []) for m in self.groups[g]} - {bulb.name}
        return bool(siblings) and all(
            self.bulbs[s].actual is False and self.bulbs[s].actual_at is not None
            and self.bulbs[s].actual_at >= bulb.mismatch_since
            for s in siblings)

    # --- classification -----------------------------------------------------

    def _neighbours(self, item, kind):
        return [i for i in self._items
                if i is not item and i["kind"] == kind and abs(i["ts"] - item["ts"]) <= self.adjacent_s]

    def _is_group_command(self, group_item):
        # A group can lose all watched lights (e.g. while they rejoin) after its publish was queued.
        members = self.groups.get(group_item["name"], [])
        copies = {i["name"] for i in self._neighbours(group_item, "bulb")
                  if i["name"] in members and not i["pending"]}
        return bool(members) and len(copies) >= min(2, len(members))

    def _was_set(self, group_item):
        if group_item["name"] not in self._group_set_at:
            return False
        set_at, state = self._group_set_at[group_item["name"]]
        return (0 <= group_item["ts"] - set_at <= self.set_window_s
                and state in (None, group_item["payload"]["state"]))

    def _is_derived_from_other_group(self, group_item):
        return not self._was_set(group_item) and any(
            self._was_set(g) for g in self._neighbours(group_item, "group"))

    def _process_group(self, item):
        if not self._is_group_command(item) or self._is_derived_from_other_group(item):
            return
        state = item["payload"]["state"] == "ON"
        self.sink.group_command(item["name"], item["payload"]["state"])
        self.sink.event("group_command", group=item["name"], state=item["payload"]["state"])
        for member in self.groups[item["name"]]:
            self._set_commanded(self.bulbs[member], state, item["ts"], "group:" + item["name"])

    def _process_bulb(self, item):
        name = item["name"]
        if name not in self.bulbs:
            return
        for g in self._neighbours(item, "group"):
            if g["name"] in self.bulb_groups.get(name, []) and self._is_group_command(g):
                return
        if item["pending"]:
            self._read_answer(self.bulbs[name], item["payload"], item["ts"])
        elif item["after_set"]:
            self._set_commanded(self.bulbs[name], item["payload"]["state"] == "ON", item["ts"], "direct")
        else:
            self._device_report(self.bulbs[name], item["payload"], item["ts"])

    # --- state transitions --------------------------------------------------

    def _set_commanded(self, bulb, state, ts, source):
        bulb.command_seq += 1
        bulb.commanded = state
        bulb.commanded_at = ts
        bulb.command_source = source
        self.sink.commanded(bulb.name, state)
        if bulb.mismatch_since is not None:
            self._end_mismatch(bulb, ts, "command")

    def _read_answer(self, bulb, payload, ts):
        sent_at = bulb.pending_read_since
        bulb.pending_read_since = None
        actual = payload["state"] == "ON"
        bulb.actual = actual
        bulb.actual_at = ts
        self.sink.read_ok(bulb.name, actual, payload.get("linkquality"), ts)

        if bulb.commanded is None:
            self._set_commanded(bulb, actual, ts, "baseline")
            bulb.verified_seq = bulb.command_seq
            return

        snapshot_seq, snapshot_at = bulb.read_snapshot or (None, None)
        if snapshot_seq != bulb.command_seq:
            return
        if sent_at is None or snapshot_at is None or sent_at - snapshot_at < self.settle_s:
            return
        self._judge(bulb, actual, payload, ts, "read")

    def _device_report(self, bulb, payload, ts):
        actual = payload["state"] == "ON"
        bulb.actual = actual
        bulb.actual_at = ts
        self.sink.reported(bulb.name, actual, payload.get("linkquality"))

        if bulb.commanded is None:
            self._set_commanded(bulb, actual, ts, "baseline")
            bulb.verified_seq = bulb.command_seq
            return
        if ts - bulb.commanded_at < self.settle_s:
            return
        self._judge(bulb, actual, payload, ts, "report")

    def _judge(self, bulb, actual, payload, ts, source):
        """Compares an observed state with the commanded one; `source` names the
        observation ("read" or "report") that ends a mismatch."""
        if actual == bulb.commanded:
            bulb.verified_seq = bulb.command_seq
            if bulb.mismatch_since is not None:
                self._end_mismatch(bulb, ts, source)
        elif bulb.mismatch_since is None:
            kind = "uncommanded_change" if bulb.verified_seq == bulb.command_seq else "missed_command"
            bulb.mismatch_since = ts
            bulb.mismatch_kind = kind
            self.sink.mismatch(bulb.name, True)
            if kind == "missed_command":
                self.sink.missed_command(bulb.name, bulb.command_source)
            else:
                self.sink.uncommanded_change(bulb.name)
            self.sink.event("mismatch_start", bulb=bulb.name, kind=kind,
                            actual="ON" if actual else "OFF",
                            commanded="ON" if bulb.commanded else "OFF",
                            command_source=bulb.command_source,
                            command_age_s=round(ts - bulb.commanded_at, 1),
                            linkquality=payload.get("linkquality"))

    def _end_mismatch(self, bulb, ts, reason):
        self.sink.mismatch(bulb.name, False)
        self.sink.event("mismatch_end", bulb=bulb.name, kind=bulb.mismatch_kind, reason=reason,
                        duration_s=round(ts - bulb.mismatch_since, 1))
        bulb.mismatch_since = None
        bulb.mismatch_kind = None
        bulb.auto_off_sent = False


# --- Prometheus / MQTT adapters -------------------------------------------------

class MetricsSink:
    def __init__(self):
        from prometheus_client import Counter, Gauge
        self.actual_on = Gauge("zigbee_light_actual_on", "Real on/off state from the last read (1 = on)", ["bulb"])
        self.commanded_on = Gauge("zigbee_light_commanded_on", "State the light was last commanded to (1 = on)", ["bulb"])
        self.mismatch_g = Gauge("zigbee_light_mismatch", "1 while the real state differs from the commanded state", ["bulb"])
        self.reachable = Gauge("zigbee_light_reachable", "0 after a read timed out, 1 after a read answered", ["bulb"])
        self.linkquality = Gauge("zigbee_light_linkquality", "Linkquality of the last read answer", ["bulb"])
        self.last_read = Gauge("zigbee_light_last_read_timestamp_seconds", "Time of the last answered read", ["bulb"])
        self.info = Gauge("zigbee_light_info", "Static light info; groups is a comma-separated list", ["bulb", "groups"])
        self.reads = Counter("zigbee_light_reads", "Answered reads", ["bulb"])
        self.read_failures = Counter("zigbee_light_read_failures", "Reads without an answer", ["bulb"])
        self.missed = Counter("zigbee_light_missed_commands", "Commands the light did not follow", ["bulb", "source"])
        self.uncommanded = Counter("zigbee_light_uncommanded_changes",
                                   "Light changed state after following its last command, without a new command", ["bulb"])
        self.group_commands = Counter("zigbee_group_commands", "Group commands seen", ["group", "state"])
        self.announces = Counter("zigbee_device_announces", "device_announce events (power loss or rejoin)", ["device"])
        self.auto_offs = Counter("zigbee_light_auto_offs", "Lone ghost lights the watcher switched off", ["bulb"])
        self._info_labels = {}

    def light_info(self, bulb, groups):
        old = self._info_labels.get(bulb)
        if old is not None and old != groups:
            self.info.remove(bulb, old)
        self._info_labels[bulb] = groups
        self.info.labels(bulb, groups).set(1)
        # Export 0 from the start so "no ghost" is a value, not a missing series.
        self.mismatch_g.labels(bulb)

    def light_removed(self, bulb):
        for metric in (self.actual_on, self.commanded_on, self.mismatch_g, self.reachable,
                       self.linkquality, self.last_read, self.info, self.reads,
                       self.read_failures, self.missed, self.uncommanded, self.auto_offs):
            label_sets = {tuple(s.labels[n] for n in metric._labelnames)
                          for family in metric.collect() for s in family.samples
                          if s.labels.get("bulb") == bulb}
            for values in label_sets:
                metric.remove(*values)
        self._info_labels.pop(bulb, None)

    def commanded(self, bulb, on):
        self.commanded_on.labels(bulb).set(1 if on else 0)

    def read_ok(self, bulb, on, linkquality, ts):
        self.actual_on.labels(bulb).set(1 if on else 0)
        self.reachable.labels(bulb).set(1)
        self.last_read.labels(bulb).set(ts)
        self.reads.labels(bulb).inc()
        if linkquality is not None:
            self.linkquality.labels(bulb).set(linkquality)

    def reported(self, bulb, on, linkquality):
        self.actual_on.labels(bulb).set(1 if on else 0)
        self.reachable.labels(bulb).set(1)
        if linkquality is not None:
            self.linkquality.labels(bulb).set(linkquality)

    def read_failed(self, bulb):
        self.reachable.labels(bulb).set(0)
        self.read_failures.labels(bulb).inc()

    def mismatch(self, bulb, flag):
        self.mismatch_g.labels(bulb).set(1 if flag else 0)

    def missed_command(self, bulb, source):
        self.missed.labels(bulb, source).inc()

    def uncommanded_change(self, bulb):
        self.uncommanded.labels(bulb).inc()

    def group_command(self, group, state):
        self.group_commands.labels(group, state).inc()

    def announce(self, device):
        self.announces.labels(device).inc()

    def auto_off(self, bulb):
        self.auto_offs.labels(bulb).inc()

    def event(self, event_type, **fields):
        log_event(event_type, **fields)


def log_event(event_type, **fields):
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event_type}
    record.update(fields)
    print(json.dumps(record, ensure_ascii=False), flush=True)


def lights_from_devices(devices, exclude):
    """Mains-powered (router) devices exposing a light, minus names matching `exclude`.

    Lights exposed per endpoint (multi-channel dimmers) publish `state_<endpoint>`
    instead of `state`; the tracker only understands `state`, so they are skipped
    and logged instead of showing up as permanently unreachable.
    """
    names = []
    for d in devices:
        definition = d.get("definition") or {}
        if d.get("type") != "Router":
            continue
        lights = [e for e in definition.get("exposes", []) if e.get("type") == "light"]
        if not lights:
            continue
        name = d.get("friendly_name")
        if any(e.get("endpoint") for e in lights):
            log_event("light_skipped", bulb=name, reason="per-endpoint state not supported")
            continue
        if exclude and re.search(exclude, name):
            continue
        names.append(name)
    return sorted(names)


def groups_from_bridge(groups, ieee_to_name):
    return {g["friendly_name"]: [ieee_to_name.get(m["ieee_address"]) for m in g.get("members", [])]
            for g in groups}


def apply_mqtt_credentials(client, environ):
    """Log in with MQTT_USERNAME/MQTT_PASSWORD when a username is set.

    Without one the client connects anonymously, which the broker rejects once
    anonymous access is switched off there.
    """
    username = environ.get("MQTT_USERNAME")
    if username:
        client.username_pw_set(username, environ.get("MQTT_PASSWORD"))


def main():
    import paho.mqtt.client as mqtt
    from prometheus_client import start_http_server

    host = os.environ.get("MQTT_HOST", "mosquitto-service.argocd.svc.cluster.local")
    port = int(os.environ.get("MQTT_PORT", "1883"))
    base = os.environ.get("Z2M_BASE_TOPIC", "zigbee2mqtt")
    interval = float(os.environ.get("POLL_INTERVAL_SECONDS", "60"))
    exclude = os.environ.get("EXCLUDE_REGEX", "")
    metrics_port = int(os.environ.get("METRICS_PORT", "9105"))
    auto_off_s = float(os.environ["AUTO_OFF_SECONDS"]) if os.environ.get("AUTO_OFF_SECONDS") else None

    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    start_http_server(metrics_port)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="zigbee-light-watcher")

    def turn_off(name):
        client.publish(f"{base}/{name}/set", json.dumps({"state": "OFF"}))

    tracker = Tracker(MetricsSink(), auto_off_s=auto_off_s, turn_off=turn_off)
    log_event("started", auto_off_s=auto_off_s)
    inbox = queue.Queue()

    def on_connect(client, userdata, flags, reason_code, properties):
        log_event("mqtt_connected", reason=str(reason_code))
        client.subscribe([(f"{base}/bridge/devices", 0), (f"{base}/bridge/groups", 0),
                          (f"{base}/bridge/event", 0), (f"{base}/+", 0), (f"{base}/+/set", 0)])

    def on_message(client, userdata, msg):
        inbox.put((msg.topic, msg.payload, time.time()))

    client.on_connect = on_connect
    client.on_message = on_message
    apply_mqtt_credentials(client, os.environ)
    client.reconnect_delay_set(1, 60)
    client.connect_async(host, port, keepalive=30)
    client.loop_start()

    ieee_to_name = {}
    raw_groups = None
    order = []
    next_index = 0
    next_read_at = time.time() + 5

    def request_read(name, now):
        tracker.begin_read(name, now)
        client.publish(f"{base}/{name}/get", json.dumps({"state": ""}))

    while True:
        try:
            topic, payload, ts = inbox.get(timeout=0.1)
            try:
                data = json.loads(payload)
            except ValueError:
                data = None
            if topic == f"{base}/bridge/devices" and isinstance(data, list):
                ieee_to_name = {d["ieee_address"]: d.get("friendly_name") for d in data}
                tracker.set_lights(lights_from_devices(data, exclude))
                if raw_groups is not None:
                    tracker.set_groups(groups_from_bridge(raw_groups, ieee_to_name))
                order = sorted(tracker.bulbs)
            elif topic == f"{base}/bridge/groups" and isinstance(data, list):
                raw_groups = data
                tracker.set_groups(groups_from_bridge(raw_groups, ieee_to_name))
            elif topic == f"{base}/bridge/event" and isinstance(data, dict):
                if data.get("type") == "device_announce":
                    name = (data.get("data") or {}).get("friendly_name")
                    if tracker.on_announce(name, ts) and tracker.bulbs[name].pending_read_since is None:
                        request_read(name, ts)
            elif topic.count("/") == 1:
                tracker.on_message(topic.split("/", 1)[1], data, ts)
            elif topic.count("/") == 2 and topic.endswith("/set"):
                # Z2M accepts any case; TOGGLE says nothing about the resulting state.
                state = str(data.get("state", "")).upper() if isinstance(data, dict) else ""
                tracker.on_set(topic.split("/")[1], ts, state if state in ("ON", "OFF") else None)
        except queue.Empty:
            pass

        now = time.time()
        tracker.process(now)
        if order and now >= next_read_at:
            name = order[next_index % len(order)]
            next_index += 1
            if tracker.bulbs[name].pending_read_since is None:
                request_read(name, now)
            next_read_at = now + interval / len(order)


if __name__ == "__main__":
    main()
