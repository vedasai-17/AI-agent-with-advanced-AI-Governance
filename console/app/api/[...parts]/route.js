export const dynamic = "force-dynamic";
export const maxDuration = 300;
async function proxy(request, context) {
  const {parts} = await context.params;
  const path = parts.map(encodeURIComponent).join("/");
  const query = new URL(request.url).search;
  const headers = new Headers();
  for (const name of ["cookie", "content-type", "x-custodian-request"]) {
    if (request.headers.has(name)) headers.set(name, request.headers.get(name));
  }
  const mutate = !["GET", "HEAD"].includes(request.method);
  if (mutate && request.headers.get("origin") && new URL(request.headers.get("origin")).host !== request.headers.get("host"))
    return new Response("Invalid origin", {status:403});
  const options = {method:request.method, headers, cache:"no-store", redirect:"manual"};
  if (mutate && request.body) Object.assign(options, {body:request.body, duplex:"half"});
  try {
    const upstream = await fetch((process.env.API_URL || "http://127.0.0.1:8100") + "/" + path + query, options);
    const outgoing = new Headers({"cache-control":"no-store"});
    for (const name of ["content-type","content-disposition","set-cookie"]) {
      if (upstream.headers.has(name)) outgoing.set(name,upstream.headers.get(name));
    }
    return new Response(upstream.body,{status:upstream.status,headers:outgoing});
  } catch {
    return Response.json({detail:"The accounts payable API is unavailable."},{status:502});
  }
}
export {proxy as GET, proxy as POST, proxy as PUT, proxy as PATCH, proxy as DELETE};
