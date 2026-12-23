/*
 * Vencord userplugin: IpadStreamDeckBridge
 * - Syncs favorite Discord Soundboards & per-user local Soundboard mutes to iPad StreamDeck
 * - Executes per-user Soundboard mute toggles and plays favorite Soundboards from the iPad
 */

import definePlugin, { PluginNative } from "@utils/types";
import { findByPropsLazy } from "@webpack";
import { FluxDispatcher, RestAPI, SelectedChannelStore, SoundboardStore } from "@webpack/common";

const Native = VencordNative.pluginHelpers.IpadStreamDeckBridge as PluginNative<typeof import("./native")>;

const SoundboardActions = findByPropsLazy("toggleLocalSoundboardMute");
const SoundboardFetcher = findByPropsLazy("maybeFetchSoundboardSounds");

let syncTimer: ReturnType<typeof setInterval> | null = null;
let pollTimer: ReturnType<typeof setInterval> | null = null;
let lastSentJson = "";

function collectState() {
    const favorites: Array<{ id: string; guildId: string; name: string; emoji: string }> = [];
    let localSoundboardMutes: string[] = [];

    try {
        const st = SoundboardStore.getOverlaySerializedState?.();
        if (st) {
            if (Array.isArray(st.localSoundboardMutes)) {
                localSoundboardMutes = st.localSoundboardMutes.map(String);
            }
            const favIds: string[] =
                (Array.isArray(st.orderedFavoritedSoundIds) && st.orderedFavoritedSoundIds.length > 0)
                    ? st.orderedFavoritedSoundIds
                    : (Array.isArray(st.favoritedSoundIds) ? st.favoritedSoundIds : []);

            const seen = new Set<string>();
            for (const sid of favIds) {
                if (!sid || seen.has(sid)) continue;
                seen.add(sid);
                const s = SoundboardStore.getSoundById?.(sid);
                if (s) {
                    favorites.push({
                        id: String(s.soundId),
                        guildId: String(s.guildId ?? "0"),
                        name: String(s.name ?? "Sound"),
                        emoji: s.emojiName ? String(s.emojiName) : "",
                    });
                }
                if (favorites.length >= 24) break;
            }
        }

        // Fallback if overlay state didn't populate favorites yet
        if (favorites.length === 0 && SoundboardStore.getFavorites) {
            const favSet = SoundboardStore.getFavorites();
            if (favSet && typeof favSet.forEach === "function") {
                favSet.forEach((sid: string) => {
                    if (favorites.length >= 24) return;
                    const s = SoundboardStore.getSoundById?.(sid);
                    if (s) {
                        favorites.push({
                            id: String(s.soundId),
                            guildId: String(s.guildId ?? "0"),
                            name: String(s.name ?? "Sound"),
                            emoji: s.emojiName ? String(s.emojiName) : "",
                        });
                    }
                });
            }
        }
    } catch {
        // Ignore transient store errors
    }

    return { favorites, localSoundboardMutes };
}

async function runCommands(raw: string) {
    if (!raw) return;
    let parsed: { commands?: Array<{ cmd: string; userId?: string; soundId?: string; guildId?: string }> };
    try {
        parsed = JSON.parse(raw);
    } catch {
        return;
    }
    const cmds = parsed?.commands;
    if (!Array.isArray(cmds) || cmds.length === 0) return;

    let didMutate = false;
    for (const c of cmds) {
        try {
            if (c.cmd === "toggleUserSB" && c.userId) {
                if (typeof SoundboardActions?.toggleLocalSoundboardMute === "function") {
                    SoundboardActions.toggleLocalSoundboardMute(c.userId);
                } else {
                    FluxDispatcher.dispatch({
                        type: "AUDIO_TOGGLE_LOCAL_SOUNDBOARD_MUTE",
                        userId: c.userId,
                    });
                }
                didMutate = true;
            } else if (c.cmd === "playSound" && c.soundId) {
                const channelId = SelectedChannelStore.getVoiceChannelId?.();
                if (channelId) {
                    const body: Record<string, string> = { sound_id: String(c.soundId) };
                    if (c.guildId && c.guildId !== "0") {
                        body.source_guild_id = String(c.guildId);
                    }
                    await RestAPI.post({
                        url: `/channels/${channelId}/send-soundboard-sound`,
                        body,
                    });
                }
            }
        } catch {
            // Ignore command errors
        }
    }

    if (didMutate) {
        setTimeout(() => { void pushState(true); }, 100);
    }
}

async function pushState(force = false) {
    try {
        const state = collectState();
        const json = JSON.stringify(state);
        if (!force && json === lastSentJson) return;
        lastSentJson = json;
        const resp = await Native.syncState(json);
        await runCommands(resp);
    } catch {
        // Ignore when iPad server is restarting
    }
}

async function pollOnce() {
    try {
        const resp = await Native.pollCommands();
        await runCommands(resp);
    } catch {
        // Ignore
    }
}

export default definePlugin({
    name: "IpadStreamDeckBridge",
    description: "Bridges Discord favorite Soundboards and per-user Soundboard mute with iPad StreamDeck",
    authors: [{ name: "Louka2b", id: 0n }],
    enabledByDefault: true,

    start() {
        lastSentJson = "";
        try {
            SoundboardFetcher?.maybeFetchSoundboardSounds?.();
        } catch {
            // Ignore
        }
        void pushState(true);
        syncTimer = setInterval(() => { void pushState(false); }, 1500);
        pollTimer = setInterval(() => { void pollOnce(); }, 250);
    },

    stop() {
        if (syncTimer) {
            clearInterval(syncTimer);
            syncTimer = null;
        }
        if (pollTimer) {
            clearInterval(pollTimer);
            pollTimer = null;
        }
    },
});
