import { DurableObject } from "cloudflare:workers";

const MAX_FRAME_BYTES = 16384;
const ROOM_RE = /^[A-Za-z0-9_-]{8,64}$/;
const TOKEN_RE = /^[A-Za-z0-9_-]{16,128}$/;

function constantTimeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const enc = new TextEncoder();
  const ba = enc.encode(a);
  const bb = enc.encode(b);
  if (ba.length !== bb.length) return false;
  let diff = 0;
  for (let i = 0; i < ba.length; i++) {
    diff |= ba[i] ^ bb[i];
  }
  return diff === 0;
}

function extractToken(request, url) {
  const qTok = url.searchParams.get("token") || url.searchParams.get("key");
  if (qTok) return qTok.trim();
  const hdr = request.headers.get("X-Record-Token");
  if (hdr) return hdr.trim();
  const auth = request.headers.get("Authorization") || "";
  if (auth.toLowerCase().startsWith("bearer ")) {
    return auth.slice(7).trim();
  }
  return "";
}

export class RecordingRoom extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    // Keepalive ping/pong handled at the edge without waking the DO from hibernation.
    this.ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));
  }

  async fetch(request) {
    const url = new URL(request.url);
    const upgrade = request.headers.get("Upgrade") || "";
    if (upgrade.toLowerCase() !== "websocket") {
      return new Response("WebSocket upgrade required", { status: 426 });
    }

    const role = url.searchParams.get("_role") || "";
    const roomId = url.searchParams.get("_room") || "";
    const token = extractToken(request, url);

    if (!TOKEN_RE.test(token)) {
      return new Response("Invalid token", { status: 401 });
    }

    if (role === "host") {
      // Replace any previous host socket for this room (e.g. after PC/app restart).
      for (const oldHost of this.ctx.getWebSockets("host")) {
        try {
          oldHost.close(1000, "Replaced by newer XiaoDesk host");
        } catch (_) {}
      }

      const pair = new WebSocketPair();
      const [client, server] = Object.values(pair);
      this.ctx.acceptWebSocket(server, ["host"]);
      server.serializeAttachment({ role: "host", token, roomId });

      try {
        server.send(JSON.stringify({ type: "relay_ready", room_id: roomId }));
      } catch (_) {}

      return new Response(null, { status: 101, webSocket: client });
    }

    if (role === "device") {
      const hosts = this.ctx.getWebSockets("host");
      if (!hosts.length) {
        // Returning HTTP 503 causes ESP32 ws->Connect() to fail immediately and play "Server offline".
        return new Response("XiaoDesk host is offline", { status: 503 });
      }

      const hostWs = hosts[0];
      const hostMeta = hostWs.deserializeAttachment() || {};
      if (!constantTimeEqual(token, hostMeta.token || "")) {
        return new Response("Unauthorized", { status: 401 });
      }

      // Allow one active recording device stream at a time per room.
      for (const oldDev of this.ctx.getWebSockets("device")) {
        try {
          oldDev.close(1000, "Replaced by new recording session");
        } catch (_) {}
      }

      const pair = new WebSocketPair();
      const [client, server] = Object.values(pair);
      this.ctx.acceptWebSocket(server, ["device"]);
      server.serializeAttachment({ role: "device", roomId });

      try {
        hostWs.send(JSON.stringify({ type: "relay_device_connected", room_id: roomId }));
      } catch (_) {}

      return new Response(null, { status: 101, webSocket: client });
    }

    return new Response("Invalid role", { status: 400 });
  }

  async webSocketMessage(ws, message) {
    const meta = ws.deserializeAttachment() || {};
    const size = typeof message === "string" ? message.length : message.byteLength;
    if (size > MAX_FRAME_BYTES) {
      try {
        ws.close(1009, "Frame too large");
      } catch (_) {}
      return;
    }

    if (meta.role === "device") {
      const hosts = this.ctx.getWebSockets("host");
      if (!hosts.length) {
        try {
          ws.close(4003, "Host offline");
        } catch (_) {}
        return;
      }
      try {
        hosts[0].send(message);
      } catch (_) {
        try {
          ws.close(4003, "Host disconnected");
        } catch (_) {}
      }
      return;
    }

    if (meta.role === "host") {
      if (typeof message === "string" && message === "ping") {
        try {
          ws.send("pong");
        } catch (_) {}
        return;
      }
      const devices = this.ctx.getWebSockets("device");
      for (const dev of devices) {
        try {
          dev.send(message);
        } catch (_) {}
      }
    }
  }

  async webSocketClose(ws, code, reason) {
    const meta = ws.deserializeAttachment() || {};
    if (meta.role === "device") {
      for (const host of this.ctx.getWebSockets("host")) {
        try {
          host.send(
            JSON.stringify({
              type: "relay_device_disconnected",
              code,
              reason: reason || "",
            })
          );
        } catch (_) {}
      }
    } else if (meta.role === "host") {
      // Only close active device streams if no other host socket replaced this one.
      const remainingHosts = this.ctx.getWebSockets("host").filter((h) => h !== ws);
      if (remainingHosts.length === 0) {
        for (const dev of this.ctx.getWebSockets("device")) {
          try {
            dev.close(4003, "Host offline");
          } catch (_) {}
        }
      }
    }
  }

  async webSocketError(ws) {
    await this.webSocketClose(ws, 1011, "WebSocket error");
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;

    if (path === "/" || path === "/health") {
      return Response.json({
        ok: true,
        service: "xiaodesk-recording-relay",
        protocol: "opus-ws-v1",
      });
    }

    // Routes:
    //   /ws/host/<roomId>?token=<token>   (XiaoDesk PC)
    //   /ws/record/<roomId>?token=<token> (ESP32 Xiaozhi)
    const match = path.match(/^\/ws\/(host|record)\/([A-Za-z0-9_-]+)$/);
    if (!match) {
      return new Response("Not found", { status: 404 });
    }

    const endpoint = match[1];
    const roomId = match[2];
    if (!ROOM_RE.test(roomId)) {
      return new Response("Invalid room ID", { status: 400 });
    }

    const id = env.RECORDING_ROOM.idFromName(roomId);
    const stub = env.RECORDING_ROOM.get(id);

    const forwardUrl = new URL(request.url);
    forwardUrl.searchParams.set("_role", endpoint === "host" ? "host" : "device");
    forwardUrl.searchParams.set("_room", roomId);

    return stub.fetch(new Request(forwardUrl.toString(), request));
  },
};
