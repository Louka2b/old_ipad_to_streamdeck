/*
 * Vencord userplugin native helper for iPad StreamDeck Bridge
 * Talks to local ipad_streamdeck.py on 127.0.0.1:8765 (zero CORS/CSP issues).
 */

import { IpcMainInvokeEvent } from "electron";
import { request } from "http";

function httpReq(method: "GET" | "POST", path: string, body?: string): Promise<string> {
    return new Promise(resolve => {
        const req = request(
            {
                hostname: "127.0.0.1",
                port: 8765,
                path,
                method,
                timeout: 1500,
                headers: body
                    ? {
                        "Content-Type": "application/json",
                        "Content-Length": Buffer.byteLength(body),
                    }
                    : undefined,
            },
            res => {
                let data = "";
                res.setEncoding("utf8");
                res.on("data", chunk => { data += chunk; });
                res.on("end", () => resolve(data));
            }
        );
        req.on("error", () => resolve(""));
        req.on("timeout", () => {
            req.destroy();
            resolve("");
        });
        if (body) req.write(body);
        req.end();
    });
}

export async function syncState(_: IpcMainInvokeEvent, jsonBody: string): Promise<string> {
    return httpReq("POST", "/api/vencord/sync", jsonBody);
}

export async function pollCommands(_: IpcMainInvokeEvent): Promise<string> {
    return httpReq("GET", "/api/vencord/poll");
}
