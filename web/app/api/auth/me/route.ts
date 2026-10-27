import { currentUser } from "@/lib/server/auth-flows";
import { clientIp } from "@/lib/server/client-ip";
import { trustProxyHeaders } from "@/lib/server/config";
import { json } from "@/lib/server/http";
import { nextCookieJar } from "@/lib/server/jar";

export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const result = await currentUser(await nextCookieJar(), clientIp(request.headers, trustProxyHeaders()));
  return json(result.body, result.status, result.headers);
}