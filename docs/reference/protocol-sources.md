# Protocol sources

`m17bench` is written clean room. Every protocol fact the code relies on comes from the two public M17 documents
below, or from our own on-air observation, and is listed here in our own words with where it came from. No reflector,
gateway or codec source was read.

| Short name | Document                                                                  | Pin                                     |
| ---------- | ------------------------------------------------------------------------- | --------------------------------------- |
| Part I     | M17 Protocol Specification, Part I: Air interface, rev 2.1.1              | `M17-Project/M17_spec` commit `9ae2874d` |
| Part II    | M17 Part II: Internet Interface (draft)                                   | `M17-Project/M17_inet` commit `133299a7` |

## Facts used

| Fact | Where it is used | Source |
| ---- | ---------------- | ------ |
| CRC: 16-bit, polynomial `0x5935`, start value `0xFFFF`, MSB first, neither input nor output reflected, no final XOR. A CRC run over data followed by its correct CRC gives 0. Test vectors: empty `0xFFFF`, `"A"` `0x206E`, `"123456789"` `0x772B`, bytes `0x00`-`0xFF` `0x1C31`. | `protocol/crc.py` | Part I, Data Link Layer, CRC |
| Addresses: up to 9 characters from a 40-symbol alphabet (space, A-Z, 0-9, `-`, `/`, `.` as 0-39), read as a base-40 number with the first character as the lowest digit; 6 bytes big-endian. 0 is reserved, all-ones is broadcast (destination only), values from 40^9 up to all-ones minus one are reserved. | `protocol/address.py` | Part I, Appendix A (Address Encoding) |
| TYPE field bit map: bit 0 packet/stream, bits 1-2 data type, 3-4 encryption type, 5-6 encryption subtype (the META type when not encrypted), 7-10 channel access number, 11 signed stream, 12-15 reserved (zero on send, ignored on receive). | `protocol/lsd.py` | Part I, Application Layer, LSF, TYPE |
| META types when unencrypted: text, GNSS, extended callsign, reserved. Text: a control byte then 13 bytes of space-padded UTF-8; high nibble is the bitmap of blocks in the message, low nibble the block carried; a receiver ORs control bytes until the nibbles match; control `0x00` means no text; at most 4 blocks. | `protocol/lsd.py` | Part I, Application Layer, LSF, META and Text Data |
| LSD is DST (6), SRC (6), TYPE (2), META (14): 28 bytes; the LSF adds a 2-byte CRC (30 bytes). | `protocol/lsd.py`, `protocol/packets.py` | Part I, Data Link Layer, Link Setup Data and CRC |
| Frame number: counts from 0, wraps after `0x7FFF` to 0; the top bit marks the last frame. | `protocol/packets.py` | Part I, Data Link Layer, Stream Mode, Stream Frames |
| Stream packet: magic `M17 `, 2-byte stream ID, 28-byte LSD, 2-byte FN, 16-byte payload, 2-byte CRC over everything before it; 54 bytes, big-endian. A 55-byte form exists only between reflectors. | `protocol/packets.py` | Part II, M17 Data Packets, Stream Mode Packets; Stream and packet mode data passed between reflectors |
| Packet-mode packet: magic `M17P`, 30-byte LSF, then a 4-825 byte payload, so at least 38 bytes (37 would collide with the interlink control packets). | `protocol/packets.py` | Part II, Packet Mode IP Packet |
| A client addressing a reflector module puts the reflector's designation left-justified in the first 8 characters of DST and the module letter in the ninth (`M17-TST T`); older reflectors forward a client's stream only when DST is addressed so. The designation is the callsign in the reflector's `PING`. | `tx/sender.py` | Part II, Reflector behaviour (legacy forwarding); Packets used for Reflectors |
| META text is not expected to change during a transmission; the bench sends one block per six frames and changes block only on frame numbers divisible by six (the LICH cycle), which the report's LSD-change rule also expects. | `tx/sender.py`, `streams/analysis.py` | Part I, Text Data; Data Link Layer, Stream Frames, LICH |
| Control packets a client meets: `CONN` and `LSTN` (11 bytes: magic, own callsign, module letter A-Z), `ACKN` and `NACK` (4 bytes), `PING` from the reflector and `PONG` from the client (10 bytes: magic, sender callsign), `DISC` with a callsign (10 bytes) to start a disconnect and bare `DISC` (4 bytes) to acknowledge it. 37-byte `CONN` and `ACKN` are reflector interlink only. | `protocol/packets.py` | Part II, Packets used for Reflectors |

## Observed on air (our own observations, not in the documents)

| Observation | Consequence for the bench |
| ----------- | ------------------------- |
| A path between the sender and us may add an extra end packet after the sender's real last frame, with FN reset to `0x8000` (last bit set, count 0). | Stream assembly must not treat that packet as a frame-number jump or a new stream. |
| Two clients behind one NAT address are separate clients to the reflector. | Clients are keyed by address and port (and callsign), never by address alone. |
