"""Read event identities from the Winline FlatBuffers catalogue snapshot."""

from struct import Struct


_UINT32 = Struct("<I")
_INT32 = Struct("<i")
_UINT16 = Struct("<H")
_UINT64 = Struct("<Q")


class _FlatBuffer:
    def __init__(self, payload):
        self.payload = payload

    def scalar(self, position, encoding):
        if not 0 <= position <= len(self.payload) - encoding.size:
            raise ValueError("Winline FlatBuffers scalar outside the snapshot")
        return encoding.unpack_from(self.payload, position)[0]

    def field(self, table, index):
        vtable = table - self.scalar(table, _INT32)
        offset_slot = 4 + _UINT16.size * index
        if offset_slot >= self.scalar(vtable, _UINT16):
            return None
        offset = self.scalar(vtable + offset_slot, _UINT16)
        return table + offset if offset else None

    def number(self, table, index, encoding=_UINT32):
        position = self.field(table, index)
        return 0 if position is None else self.scalar(position, encoding)

    def pointer(self, table, index):
        position = self.field(table, index)
        if position is None:
            return None
        offset = self.scalar(position, _UINT32)
        return position + offset if offset else None

    def tables(self, table, index):
        vector = self.pointer(table, index)
        if vector is None:
            return
        count = self.scalar(vector, _UINT32)
        first = vector + _UINT32.size
        if count > (len(self.payload) - first) // _UINT32.size:
            raise ValueError("Winline FlatBuffers vector outside the snapshot")
        for index in range(count):
            position = first + index * _UINT32.size
            yield position + self.scalar(position, _UINT32)

    def text(self, table, index):
        address = self.pointer(table, index)
        if address is None:
            return ""
        start = address + _UINT32.size
        end = start + self.scalar(address, _UINT32)
        if end > len(self.payload):
            raise ValueError("Winline FlatBuffers string outside the snapshot")
        return self.payload[start:end].decode("utf-8")


def _decode_markets(buffer, event):
    for market in buffer.tables(event, 15):
        yield {
            "id": buffer.number(market, 0),
            "specifiers": buffer.text(market, 1),
            "outcomes": [
                {
                    "id": buffer.number(outcome, 0),
                    "odds": buffer.number(outcome, 1) / 100,
                    "binary_field3_present": buffer.field(outcome, 3) is not None,
                }
                for outcome in buffer.tables(market, 7)
            ],
        }


def decode_events(payload, include_markets=False):
    """Yield event identities and optionally markets in the events.json format."""
    buffer = _FlatBuffer(payload)
    root = buffer.scalar(0, _UINT32)
    for event in buffer.tables(root, 3):
        record = {
            "id": buffer.number(event, 0),
            "sport_id": buffer.number(event, 8),
            "category_id": buffer.number(event, 9),
            "tournament_id": buffer.number(event, 10),
            "scheduled": buffer.number(event, 11, _UINT64),
            "tracker_ref": buffer.text(event, 33),
            "competitors": [
                {"id": buffer.number(competitor, 0), "name": buffer.text(competitor, 1)}
                for competitor in buffer.tables(event, 14)
            ],
        }
        if include_markets:
            record["markets"] = list(_decode_markets(buffer, event))
        yield record
