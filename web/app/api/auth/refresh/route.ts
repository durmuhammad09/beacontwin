import { currentUser } from "@/lib/server/auth-flows";
import { postFlow } from "@/lib/server/route";

// Forces the same refresh-if-needed logic as every data request; the browser never handles tokens.
export const POST = postFlow((jar, _input, ip) => currentUser(jar, ip), { body: false });