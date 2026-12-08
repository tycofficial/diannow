"""Send on a live TURN channel without scheduling one task per datagram.

Only already-bound, unexpired channels use the fast path. Authentication,
initial binding, refresh, TCP padding and allocation cleanup stay in aioice.
The patch belongs to one allocation and never changes a library class.
"""
import socket
import struct
import time


def install_bound_channel_send(transport, clock=time.time):
    existing=getattr(transport,'_desktop_turn_fast_path',None)
    if existing is not None:return existing
    inner=getattr(transport,'_TurnTransport__inner_protocol',None)
    fields=('peer_to_channel','peer_connect_waiters','channel_refresh_at','_send')
    if inner is None or not all(hasattr(inner,name) for name in fields):return None
    writer=getattr(inner,'transport',None)
    sock=writer.get_extra_info('socket') if writer is not None and hasattr(writer,'get_extra_info') else None
    if sock is not None and getattr(sock,'type',None)==socket.SOCK_STREAM:
        try:
            sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,262144)
        except OSError:
            pass
    original=transport.sendto
    state={'boundPackets':0,'fallbackPackets':0,'sendErrors':0}
    def sendto(data,addr):
        if getattr(transport,'_TurnTransport__close_task',None) is not None:return
        channel=inner.peer_to_channel.get(addr)
        if channel is None or addr in inner.peer_connect_waiters or clock()>inner.channel_refresh_at.get(channel,0):
            state['fallbackPackets']+=1
            return original(data,addr)
        try:
            inner._send(struct.pack('!HH',channel,len(data))+data)
            state['boundPackets']+=1
        except Exception as error:
            # Match TurnTransport._send_done: a socket error belongs to the
            # receiving protocol, not the RTP task calling this synchronous API.
            state['sendErrors']+=1
            if inner.receiver is not None:inner.receiver.error_received(error)
    transport.sendto=sendto
    transport._desktop_turn_fast_path=state
    return state


def install_fast_sctp_rto(sctp, rto_initial=0.4, rto_min=0.12, rto_max=10.0):
    if sctp is None or getattr(sctp,'_desktop_fast_rto',False):return
    if not all(hasattr(sctp,name) for name in ('_rto','_srtt','_rttvar','_update_rto')):return
    if sctp._srtt is None:
        sctp._rto=min(sctp._rto,rto_initial)
    original=sctp._update_rto
    def update_rto(R):
        original(R)
        if sctp._srtt is not None and sctp._rttvar is not None:
            sctp._rto=max(rto_min,min(sctp._srtt+4*sctp._rttvar,rto_max))
    sctp._update_rto=update_rto
    sctp._desktop_fast_rto=True


def install_turn_fast_path(peer):
    connections={item.receiver.transport.transport._connection for item in peer.getTransceivers()}
    if peer.sctp:
        install_fast_sctp_rto(peer.sctp)
        connections.add(peer.sctp.transport.transport._connection)
    return [state for connection in connections for protocol in connection._protocols
            if (state:=install_bound_channel_send(protocol.transport)) is not None]
