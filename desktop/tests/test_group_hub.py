import aiohttp
from yarl import URL

from duplex_service import protocol
from duplex_service.group import Member, join_text, member_id, now_ms
from helpers import connected, paired, receive, run, running
from test_group import Phone


async def hello(ws, phone, group=None):
    payload = {"name": "Pixel", "capabilities": ["group"], "key": phone.public} | ({"group": group} if group else {})
    await ws.send_str(protocol.build("hello", payload))
    reply = await receive(ws)
    assert reply.type == "hello"
    return reply


async def join(port, fingerprint, body):
    url = URL.build(scheme="https", host="127.0.0.1", port=port, path="/v1/group/join")
    async with aiohttp.ClientSession() as session:
        async with session.post(url, json=body, ssl=aiohttp.Fingerprint(fingerprint)) as response:
            return response.status, await response.json()


def test_first_phone_founds_the_group_and_is_admitted(tmp_path):
    async def scenario():
        async with running(tmp_path, group=True) as (server, port):
            hub = server.hub
            phone = Phone()
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                reply = await hello(ws, phone)
                assert "group" in reply.payload["capabilities"]
                assert reply.payload["key"] == hub.group.signer.key
                assert reply.payload["group"] == hub.group.id
                sync = await receive(ws)
                assert sync.type == "group.sync"
                assert phone.id in [m["id"] for m in sync.payload["members"]]
            assert server.store.members() == {cred.device_id: phone.id}

    run(scenario())


def test_phone_from_a_group_admits_a_new_computer(tmp_path):
    async def scenario():
        async with running(tmp_path, label="a", group=True) as (a, port_a), \
                running(tmp_path, label="b", group=True) as (b, port_b):
            phone = Phone()
            cred_a = await paired(a, port_a)
            async with connected(port_a, cred_a) as ws:
                await hello(ws, phone)
                state = (await receive(ws)).payload
            group_id = a.hub.group.id
            cred_b = await paired(b, port_b)
            async with connected(port_b, cred_b) as ws:
                reply = await hello(ws, phone, group_id)
                assert "group" not in reply.payload
                signer = b.hub.group.signer
                draft = Member(signer.id, "computer", signer.key, signer.pin, phone.id, now_ms(), "")
                admission = Member(**{**draft.__dict__, "sig": phone.sign(draft.text(group_id))})
                await ws.send_str(protocol.build("group.sync", state | {"members": state["members"] + [admission.to_dict()]}))
                sync = await receive(ws)
                assert sync.type == "group.sync"
            assert b.hub.group.id == group_id
            assert b.store.members() == {cred_b.device_id: phone.id}

    run(scenario())


def test_join_gives_a_credential_without_pairing_and_removal_revokes(tmp_path):
    async def scenario():
        async with running(tmp_path, group=True) as (server, port):
            hub = server.hub
            first = Phone()
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                await hello(ws, first)
                await receive(ws)
            group_id = hub.group.id
            # A second phone admitted elsewhere in the group asks to join here; its admission travels in "state".
            second = Phone()
            draft = Member(second.id, "phone", second.public, None, first.id, now_ms(), "")
            admission = Member(**{**draft.__dict__, "sig": first.sign(draft.text(group_id))})
            state = hub.group.state.payload()
            state["members"].append(admission.to_dict())
            at = now_ms()
            body = {
                "v": 1, "group": group_id, "member": second.id, "at": at, "device_name": "Flip",
                "sig": second.sign(join_text(group_id, hub.group.signer.pin, second.id, at)), "state": state,
            }
            status, answer = await join(port, server.identity.fingerprint, body)
            assert status == 200, answer
            assert answer["server_name"] == "Desktop"
            joined = answer["device_id"]
            assert server.store.members()[joined] == second.id
            status, again = await join(port, server.identity.fingerprint, body)
            assert status == 200 and again["device_id"] == joined and again["token"] != answer["token"]
            assert server.store.authenticate(joined, answer["token"]) is None

            assert (await join(port, server.identity.fingerprint, body | {"at": at - 10 * 60_000}))[0] == 403
            stranger = Phone()
            bad = body | {"member": stranger.id, "sig": stranger.sign(join_text(group_id, hub.group.signer.pin, stranger.id, at))}
            assert await join(port, server.identity.fingerprint, bad) == (403, {"v": 1, "error": "not_member"})
            assert (await join(port, server.identity.fingerprint, body | {"group": "x"}))[0] == 400

            # Unpairing on the computer removes the phone from the whole group.
            assert await hub.revoke(joined, spread=True)
            assert not hub.group.state.valid(second.id)
            assert (await join(port, server.identity.fingerprint, body | {"at": now_ms(), "sig": second.sign(
                join_text(group_id, hub.group.signer.pin, second.id, now_ms()))}))[0] in (403,)

    run(scenario())


def test_computer_removed_from_the_group_drops_group_pairings(tmp_path):
    async def scenario():
        async with running(tmp_path, group=True) as (server, port):
            hub = server.hub
            phone = Phone()
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                await hello(ws, phone)
                state = (await receive(ws)).payload
                me = hub.group.signer.id
                from duplex_service.group import Removal

                draft = Removal(me, phone.id, now_ms() + 1, "")
                removal = Removal(me, phone.id, draft.at, phone.sign(draft.text(state["group"])))
                await ws.send_str(protocol.build("group.sync", state | {"removals": [removal.to_dict()]}))
                closed = await ws.receive()
                assert closed.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
            assert hub.group.id is None
            assert server.store.list() == []

    run(scenario())


def test_without_group_capability_nothing_changes(tmp_path):
    async def scenario():
        async with running(tmp_path, group=True) as (server, port):
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": []}))
                reply = await receive(ws)
                await ws.send_str(protocol.build("ping", {}))
                assert (await receive(ws)).type == "pong"
            assert server.hub.group.id is None and "group" not in reply.payload

    run(scenario())


assert member_id


def test_computer_relays_between_two_phones_of_the_group(tmp_path):
    async def scenario():
        async with running(tmp_path, group=True) as (server, port):
            first, second = Phone(), Phone()
            cred_1 = await paired(server, port)
            cred_2 = await paired(server, port)
            async with connected(port, cred_1) as ws1, connected(port, cred_2) as ws2:
                for ws, phone in ((ws1, first), (ws2, second)):
                    await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": ["group", "relay"], "key": phone.public}))
                    while (await receive(ws)).type != "group.sync":
                        pass
                offer = protocol.build("text.offer", {"text": "do outro celular", "to": second.id})
                await ws1.send_str(offer)
                relayed = await receive(ws2)
                while relayed.type != "text.offer":
                    relayed = await receive(ws2)
                assert relayed.payload == {"text": "do outro celular", "from": first.id}
                await ws2.send_str(protocol.build("ack", {"re": relayed.id}))
                answer = await receive(ws1)
                while answer.type not in ("ack", "error"):
                    answer = await receive(ws1)
                assert (answer.type, answer.payload) == ("ack", {"re": protocol.parse(offer).id})
                assert server.store.activity() == []

                stranger = Phone()
                lost = protocol.build("link.offer", {"url": "https://example.org/", "to": stranger.id})
                await ws1.send_str(lost)
                answer = await receive(ws1)
                while answer.type not in ("ack", "error"):
                    answer = await receive(ws1)
                assert answer.payload == {"code": "offline", "re": protocol.parse(lost).id}

    run(scenario())


def test_device_claiming_the_group_without_admission_is_not_admitted(tmp_path):
    async def scenario():
        async with running(tmp_path, group=True) as (server, port):
            first = Phone()
            cred = await paired(server, port)
            async with connected(port, cred) as ws:
                await hello(ws, first)
                await receive(ws)
            group_id = server.hub.group.id
            intruder = Phone()
            cred_2 = await paired(server, port)
            async with connected(port, cred_2) as ws:
                await hello(ws, intruder, group_id)
            assert not server.hub.group.state.valid(intruder.id)
            assert cred_2.device_id not in server.store.members()

    run(scenario())
