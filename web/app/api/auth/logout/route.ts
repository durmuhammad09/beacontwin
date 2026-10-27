import { logout } from "@/lib/server/auth-flows";
import { postFlow } from "@/lib/server/route";

export const POST = postFlow((jar, _input, ip) => logout(jar, ip), { body: false });