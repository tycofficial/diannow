import {readFile,readdir} from 'node:fs/promises';
// Export only the reviewed runtime sources and direct verification scripts.
// Credentials, local service configuration, logs, outputs and environments
// stay outside this allowlist; .env.example contains placeholders only.
const runtimePaths=['index.html','.nojekyll','README.md','THIRD_PARTY.md','requirements.txt','package.json','.gitignore','.env.example','.openai/hosting.json','worker/index.js','web/viewer.html','web/gestures.mjs','docs/index.html','docs/.nojekyll','scripts/build.mjs','scripts/validate-artifact.mjs','scripts/export-public-source.mjs','scripts/rtc_agent.py','scripts/remote_input.py','scripts/desktop_audio.py','scripts/audio_routing.py','scripts/touch_injection.py','scripts/display_target.py','scripts/install-signed-drivers.ps1','scripts/configure-desktop-network.ps1','scripts/low_latency_rtp.py','scripts/rtp_scheduling.py','scripts/ice_consent.py','scripts/turn_flow_control.py','scripts/turn_proxy.py'];
runtimePaths.push('scripts/control_transport.py','scripts/paired-wifi/shared_microphone.py');
runtimePaths.push('scripts/display_clone.py','scripts/display_adaptive.py','scripts/paired-wifi/desktop_apps.py','wifi/glass.js','wifi/glass.css','docs/wifi/glass.js','docs/wifi/glass.css');
runtimePaths.push('scripts/paired-wifi/viewer-pointer.js','scripts/paired-wifi/viewer-microphone.js','scripts/paired-wifi/window_controls.py','scripts/paired-wifi/window_scene.py','wifi/window-scene.js','docs/wifi/window-scene.js');
runtimePaths.push('wifi/input-health.js','docs/wifi/input-health.js');
runtimePaths.push('scripts/rtp_send_time.py','scripts/ice_mdns.py');
runtimePaths.push('scripts/repair_headroom.py','scripts/session_state.py','web/session-state.mjs');
runtimePaths.push('version.json','docs/version.json');
runtimePaths.push('scripts/bitrate_stability.py');
runtimePaths.push('scripts/stream_profile.py');
runtimePaths.push('scripts/realtime_clock.py');
runtimePaths.push('scripts/encoded_pipeline.py');
runtimePaths.push('scripts/video_retransmission.py');
runtimePaths.push('scripts/turn_route.py');
runtimePaths.push('scripts/turn_fast_path.py');
runtimePaths.push('scripts/capture_recovery.py');
runtimePaths.push('scripts/audio_buffer.py');
runtimePaths.push('scripts/audio_receiver.py');
runtimePaths.push('scripts/display_switch.py');
runtimePaths.push('scripts/media_encoder.py','scripts/shared_video.py');
runtimePaths.push('scripts/delivery_acceptance.py');
runtimePaths.push('scripts/publish-viewer.mjs','scripts/paired-wifi/build.py','scripts/paired-wifi/host.py','scripts/paired-wifi/access_grants.py','scripts/paired-wifi/password_access.py','scripts/paired-wifi/password_upgrade.py','scripts/paired-wifi/warm_transport.py','scripts/paired-wifi/README.md','wifi/index.html','wifi/signal.js','wifi/access.js','wifi/version.json','docs/wifi/index.html','docs/wifi/signal.js','docs/wifi/access.js','docs/wifi/version.json');
runtimePaths.push('scripts/paired-wifi/deferred_audio.py','scripts/paired-wifi/pad_host.py','scripts/paired-wifi/browser_access.py','web/trackpad.html','wifi/recovery.js','wifi/mode.js','wifi/pad.js','wifi/host-directory.json','wifi/pad-gestures.js','docs/wifi/recovery.js','docs/wifi/mode.js','docs/wifi/pad.js','docs/wifi/host-directory.json','docs/wifi/pad-gestures.js');
runtimePaths.push('scripts/paired-wifi/accessory_access.py','scripts/paired-wifi/login_captcha.py','scripts/paired-wifi/rotate_access.py');
const checks=(await readdir('scripts',{withFileTypes:true})).filter(entry=>entry.isFile()&&/^verify-[a-z0-9-]+\.(?:py|mjs)$/.test(entry.name)).map(entry=>'scripts/'+entry.name).sort();
const paths=[...runtimePaths,'scripts/desktop_host.py','scripts/build-desktop.ps1','scripts/install-desktop.ps1',...checks];
const files=await Promise.all(paths.map(async path=>({path,mode:'100644',type:'blob',content:await readFile(path,'utf8')})));
process.stdout.write(JSON.stringify(files));
