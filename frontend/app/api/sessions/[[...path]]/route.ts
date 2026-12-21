import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";

const BACKEND_URL =
  process.env.BACKEND_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  "http://localhost:3001";
const ulid = /^[0-7][0-9A-HJKMNP-TV-Z]{25}$/;
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

async function forward(
  req: NextRequest,
  { params }: { params: { path?: string[] } },
) {
  const host = req.headers.get("host") ?? "";
  if (!/^(?:localhost|127\.0\.0\.1)(?::[0-9]+)?$/i.test(host)) {
    return NextResponse.json(
      { error: "ローカルから接続してください。" },
      { status: 403 },
    );
  }
  const parts = params.path ?? [];
  const isGet = req.method === "GET";
  if (
    parts.length &&
    ((!ulid.test(parts[0]) && !uuid.test(parts[0])) ||
      (isGet
        ? parts.length !== 1
        : parts.length !== 2 || parts[1] !== "messages"))
  ) {
    return NextResponse.json(
      { error: "会話が見つかりません。" },
      { status: 404 },
    );
  }
  if (!isGet) {
    const origin = req.headers.get("origin");
    if (origin && origin !== `http://${host}` && origin !== `https://${host}`) {
      return NextResponse.json(
        { error: "同一オリジンから送信してください。" },
        { status: 403 },
      );
    }
    if (
      req.headers.get("content-type")?.split(";", 1)[0] !== "application/json"
    ) {
      return NextResponse.json(
        { error: "JSONで送信してください。" },
        { status: 415 },
      );
    }
  }
  try {
    const path = ["sessions", ...parts].join("/");
    const result = await fetch(`${BACKEND_URL}/${path}`, {
      method: req.method,
      headers: isGet ? undefined : { "Content-Type": "application/json" },
      body: isGet ? undefined : await req.text(),
      cache: "no-store",
      signal: req.signal,
    });
    return new Response(result.body, {
      status: result.status,
      headers: {
        "Content-Type":
          result.headers.get("content-type") ?? "application/json",
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
      },
    });
  } catch {
    return NextResponse.json(
      { error: "バックエンドに接続できません。" },
      { status: 502 },
    );
  }
}

export { forward as GET, forward as POST };
