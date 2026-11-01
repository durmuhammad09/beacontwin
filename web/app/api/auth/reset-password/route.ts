import { resetPassword } from "@/lib/server/auth-flows";
import { postFlow } from "@/lib/server/route";

export const POST = postFlow(resetPassword);
