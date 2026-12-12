"""Negotiate data on its own ICE/DTLS transport when the offer permits it."""
from aiortc import RTCSessionDescription,sdp

def isolate_control(description,enabled=True):
    if not enabled:return description,False
    parsed=sdp.SessionDescription.parse(description.sdp)
    applications=[media for media in parsed.media if media.kind=='application']
    media=[media for media in parsed.media if media.kind in ['audio','video']]
    if len(applications)!=1 or not media:return description,False
    application=applications[0]
    # max-bundle / bundle-only offers do not have an independent data port.
    if application.port==0:return description,False
    # Port 9 is also a placeholder. Some mobile offers finish gathering
    # without any independent application candidates. Accept their BUNDLE
    # instead of opening an empty checklist for SCTP. A local answer here
    # is intentionally pre-gather, so this check applies only to offers.
    if description.type=='offer' and not application.ice_candidates:
        return description,False
    # A partially gathered TCP fallback can have a relay for video only.
    # Accept BUNDLE in that case rather than stranding the control stream.
    if (any(c.type=='relay' for c in media[0].ice_candidates)
            and not any(c.type=='relay' for c in application.ice_candidates)):
        return description,False
    control_mid=application.rtp.muxId
    changed=False
    for group in parsed.group:
        if group.semantic=='BUNDLE' and control_mid in group.items and len(group.items)>1:
            group.items=[mid for mid in group.items if mid!=control_mid];changed=True
    return (RTCSessionDescription(sdp=str(parsed),type=description.type),True) if changed else (description,False)
