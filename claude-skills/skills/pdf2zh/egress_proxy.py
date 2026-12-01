"""Relay traffic out of an internal Docker network, but only to fixed targets.

run.sh runs this proxy as the only route out of the internal Docker network
that the pdf2zh container sits on. The proxy offers two modes:

- CONNECT tunnels to an allowlist of host:port pairs, for HTTPS APIs such as
  Gemini. The proxy never decrypts traffic and refuses every other request
  method, so plain HTTP cannot leave the network.
- Raw TCP forwards from a local port to one fixed target, for plain-HTTP
  services such as a host-side Ollama.
"""

import argparse
import asyncio
import logging
import sys
from dataclasses import dataclass

MAX_REQUEST_HEAD_BYTES = 8192
REQUEST_HEAD_TIMEOUT_SECONDS = 10
UPSTREAM_CONNECT_TIMEOUT_SECONDS = 15
COPY_CHUNK_BYTES = 65536

logger = logging.getLogger("egress_proxy")


@dataclass(frozen=True)
class ConnectTarget:
    """A host and TCP port that a client asked to tunnel to."""

    host: str
    port: int

    def format(self) -> str:
        return f"{self.host}:{self.port}"


def parse_target(text: str) -> ConnectTarget | None:
    """Returns the target named by a host:port string, or None if malformed."""
    host, separator, port_text = text.strip().rpartition(":")
    if not separator or not host or not port_text.isdigit():
        return None
    return ConnectTarget(host=host.lower(), port=int(port_text))


def parse_connect_line(request_line: str) -> ConnectTarget | None:
    """Returns the target of a CONNECT request line, or None for other lines."""
    parts = request_line.split()
    if len(parts) != 3 or parts[0] != "CONNECT":
        return None
    return parse_target(parts[1])


async def send_status(writer: asyncio.StreamWriter, status: str) -> None:
    writer.write(f"HTTP/1.1 {status}\r\n\r\n".encode())
    await writer.drain()


async def copy_stream(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        while chunk := await reader.read(COPY_CHUNK_BYTES):
            writer.write(chunk)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()


async def read_request_line(reader: asyncio.StreamReader) -> str | None:
    """Reads the request head and returns its first line, or None on failure."""
    try:
        head = await asyncio.wait_for(
            reader.readuntil(b"\r\n\r\n"), REQUEST_HEAD_TIMEOUT_SECONDS
        )
    except (
        asyncio.TimeoutError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
        ConnectionError,
    ):
        return None
    return head.decode("latin-1").split("\r\n", 1)[0]


async def handle_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    allowed_targets: frozenset[ConnectTarget],
) -> None:
    request_line = await read_request_line(client_reader)
    if request_line is None:
        client_writer.close()
        return
    target = parse_connect_line(request_line)
    if target is None:
        logger.warning("refused non-CONNECT request: %s", request_line[:200])
        await send_status(client_writer, "405 Method Not Allowed")
        client_writer.close()
        return
    if target not in allowed_targets:
        logger.warning("refused target %s", target.format())
        await send_status(client_writer, "403 Forbidden")
        client_writer.close()
        return
    try:
        upstream_reader, upstream_writer = await asyncio.wait_for(
            asyncio.open_connection(target.host, target.port),
            UPSTREAM_CONNECT_TIMEOUT_SECONDS,
        )
    except (OSError, asyncio.TimeoutError) as error:
        logger.warning("cannot reach %s: %s", target.format(), error)
        await send_status(client_writer, "502 Bad Gateway")
        client_writer.close()
        return
    logger.info("tunneling to %s", target.format())
    await send_status(client_writer, "200 Connection Established")
    await asyncio.gather(
        copy_stream(client_reader, upstream_writer),
        copy_stream(upstream_reader, client_writer),
    )


@dataclass(frozen=True)
class PortForward:
    """A local port whose connections are relayed to one fixed target."""

    listen_port: int
    target: ConnectTarget


def parse_forward(text: str) -> PortForward | None:
    """Returns the forward named by LISTEN_PORT=host:port, or None if malformed."""
    port_text, separator, target_text = text.partition("=")
    target = parse_target(target_text)
    if not separator or not port_text.isdigit() or target is None:
        return None
    return PortForward(listen_port=int(port_text), target=target)


async def relay_to_target(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    target: ConnectTarget,
) -> None:
    try:
        upstream_reader, upstream_writer = await asyncio.wait_for(
            asyncio.open_connection(target.host, target.port),
            UPSTREAM_CONNECT_TIMEOUT_SECONDS,
        )
    except (OSError, asyncio.TimeoutError) as error:
        logger.warning("cannot reach %s: %s", target.format(), error)
        client_writer.close()
        return
    await asyncio.gather(
        copy_stream(client_reader, upstream_writer),
        copy_stream(upstream_reader, client_writer),
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=3128)
    parser.add_argument(
        "--allow",
        action="append",
        default=[],
        help="host:port that clients may tunnel to; repeat for more targets",
    )
    parser.add_argument(
        "--forward",
        action="append",
        default=[],
        help="LISTEN_PORT=host:port to relay raw TCP to a fixed target, for "
        "plain-HTTP services such as Ollama; repeat for more ports",
    )
    args = parser.parse_args(argv)
    if not args.allow and not args.forward:
        parser.error("give at least one --allow or --forward")
    return args


def build_allowlist(allow_args: list[str]) -> frozenset[ConnectTarget]:
    """Returns the parsed allowlist; exits with status 1 on a malformed entry."""
    targets = [parse_target(text) for text in allow_args]
    if None in targets:
        sys.exit(f"egress_proxy: malformed --allow value in {allow_args}")
    return frozenset(target for target in targets if target is not None)


def build_forwards(forward_args: list[str]) -> list[PortForward]:
    """Returns the parsed forwards; exits with status 1 on a malformed entry."""
    forwards = [parse_forward(text) for text in forward_args]
    if None in forwards:
        sys.exit(f"egress_proxy: malformed --forward value in {forward_args}")
    return [forward for forward in forwards if forward is not None]


async def start_connect_server(
    port: int, allowed_targets: frozenset[ConnectTarget]
) -> asyncio.Server:
    server = await asyncio.start_server(
        lambda reader, writer: handle_client(reader, writer, allowed_targets),
        host="0.0.0.0",
        port=port,
        limit=MAX_REQUEST_HEAD_BYTES,
    )
    allowed_text = ", ".join(sorted(t.format() for t in allowed_targets))
    logger.info("tunneling CONNECT on port %d to %s", port, allowed_text)
    return server


async def start_forward_server(forward: PortForward) -> asyncio.Server:
    server = await asyncio.start_server(
        lambda reader, writer: relay_to_target(reader, writer, forward.target),
        host="0.0.0.0",
        port=forward.listen_port,
    )
    logger.info(
        "forwarding port %d to %s", forward.listen_port, forward.target.format()
    )
    return server


async def serve(
    port: int,
    allowed_targets: frozenset[ConnectTarget],
    forwards: list[PortForward],
) -> None:
    servers = [await start_forward_server(forward) for forward in forwards]
    if allowed_targets:
        servers.append(await start_connect_server(port, allowed_targets))
    # run.sh and the smoke test wait for this line before starting clients.
    logger.info("listening")
    await asyncio.gather(*(server.serve_forever() for server in servers))


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="egress_proxy: %(message)s"
    )
    args = parse_args(sys.argv[1:])
    asyncio.run(
        serve(args.port, build_allowlist(args.allow), build_forwards(args.forward))
    )


if __name__ == "__main__":
    main()
