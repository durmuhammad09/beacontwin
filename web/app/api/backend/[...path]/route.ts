import { appOrigin, maxBodyBytes, trustedProxyHops, trustProxyHeaders } from "@/lib/server/config";
import { nextCookieJar } from "@/lib/server/jar";
import { handleProxy } from "@/lib/server/proxy";

export const dynamic = "force-dynamic";

type Context = { params: Promise<{ path: string[] }> };

async function handle(request: Request, context: Context): Promise<Response> {
  const { path } = await context.params;
  return handleProxy(request, path, await nextCookieJar(), {
    maxBodyBytes: maxBodyBytes(),
    appOrigin: appOrigin(),
    trustProxy: trustProxyHeaders(),
    proxyHops: trustedProxyHops(),
  });
}

export const GET = handle;
export const POST = handle;
export const PUT = handle;
export const PATCH = handle;
export const DELETE = handle;
// HEAD / OPTIONS are not exported: Next answers 405.