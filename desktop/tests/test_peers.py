import asyncio
import time

from duplex_service import protocol
from duplex_service.group import Member, now_ms
from helpers import connected, paired, receive, run, running
from test_group import Phone


async def until(what, condition, seconds=10.0):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"tempo esgotado: {what}")
        await asyncio.sleep(0.05)


async def phone_joins(server, port, phone, group=None):
    """Pairs a phone with this computer and answers its hello; returns the group.sync it got, if any."""
    cred = await paired(server, port)
    async with connected(port, cred) as ws:
        payload = {"name": "Pixel", "capabilities": ["group"], "key": phone.public} | ({"group": group} if group else {})
        await ws.send_str(protocol.build("hello", payload))
        await receive(ws)
        if group is None:
            return (await receive(ws)).payload
        return None


def test_two_computers_of_a_group_link_up_and_exchange(tmp_path):
    async def scenario():
        async with running(tmp_path, label="a", group=True, name="Casa") as (a, port_a), \
                running(tmp_path, label="b", group=True, name="Notebook") as (b, port_b):
            phone = Phone()
            state = await phone_joins(a, port_a, phone)
            group_id = a.hub.group.id
            # The phone brings computer B into the group, as the app does after pairing.
            cred_b = await paired(b, port_b)
            async with connected(port_b, cred_b) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": ["group"], "key": phone.public, "group": group_id}))
                await receive(ws)
                signer = b.hub.group.signer
                draft = Member(signer.id, "computer", signer.key, signer.pin, phone.id, now_ms(), "")
                admission = Member(**{**draft.__dict__, "sig": phone.sign(draft.text(group_id))})
                await ws.send_str(protocol.build("group.sync", state | {"members": state["members"] + [admission.to_dict()]}))
                await receive(ws)
            # From here on nothing is copied by hand: B reaches A by A's profile and tells A about itself.

            await until("computadores ligados", lambda: any(
                v.connected and a.hub.computer_member(v.device.id) for v in a.hub.devices()
            ) and any(v.connected and b.hub.computer_member(v.device.id) for v in b.hub.devices()))
            b_on_a = next(v.device for v in a.hub.devices() if a.hub.computer_member(v.device.id))
            a_on_b = next(v.device for v in b.hub.devices() if b.hub.computer_member(v.device.id))
            assert b_on_a.name == "Notebook" and a_on_b.name == "Casa"

            received = []
            b.hub.subscribe(lambda event, data: received.append((event, data)))
            item = await a.hub.send_text(b_on_a.id, "de um computador para o outro")
            await until("texto chega e é confirmado", lambda: next(x for x in a.hub.store.activity() if x.id == item.id).delivered)
            assert any(e == "activity-added" and d.content == "de um computador para o outro" for e, d in received)

            await a.hub.send_clipboard("copiado na Casa")
            await until("área de transferência no outro", lambda: ("clipboard-received", "copiado na Casa") in received)

            source = tmp_path / "foto.jpg"
            source.write_bytes(b"\xff\xd8" + b"x" * 300_000)
            sent = await a.hub.send_file(b_on_a.id, source)
            await until("oferta chega", lambda: b.hub.transfers.get(sent.id) is not None)
            await b.hub.transfers.accept(sent.id)
            await until("arquivo enviado", lambda: a.hub.transfers.get(sent.id).state == "done")
            await until("arquivo recebido", lambda: b.hub.transfers.get(sent.id).state == "done")
            assert open(b.hub.transfers.get(sent.id).path, "rb").read() == source.read_bytes()

            # Removing B from the group on A drops the link and B's pairing on A.
            assert await a.hub.revoke(b_on_a.id, spread=True)
            await until("ligação desfeita", lambda: a.hub.peers.link(b.hub.group.signer.id) is None)

    run(scenario())


def test_presence_reaches_phones_and_the_other_computer(tmp_path):
    async def scenario():
        async with running(tmp_path, label="a", group=True, name="Casa") as (a, port_a), \
                running(tmp_path, label="b", group=True, name="Notebook") as (b, port_b):
            phone = Phone()
            state = await phone_joins(a, port_a, phone)
            group_id = a.hub.group.id
            cred_b = await paired(b, port_b)
            async with connected(port_b, cred_b) as ws:
                await ws.send_str(protocol.build("hello", {"name": "Pixel", "capabilities": ["group", "presence"], "key": phone.public, "group": group_id}))
                await receive(ws)
                signer = b.hub.group.signer
                draft = Member(signer.id, "computer", signer.key, signer.pin, phone.id, now_ms(), "")
                admission = Member(**{**draft.__dict__, "sig": phone.sign(draft.text(group_id))})
                await ws.send_str(protocol.build("group.sync", state | {"members": state["members"] + [admission.to_dict()]}))
                await until("computadores ligados", lambda: a.hub.devices() and any(
                    v.connected for v in a.hub.devices() if a.hub.computer_member(v.device.id)))
                await until("presença inicial", lambda: b.hub.another_active())
                await a.hub.set_active(False)
                await until("A fora de uso chega a B", lambda: not b.hub.another_active())
                await b.hub.set_active(False)
                seen = []
                while True:
                    msg = await receive(ws)
                    seen.append(msg.type)
                    if msg.type == "presence" and msg.payload == {"active": False}:
                        break

    run(scenario())
