from draft_input import DraftInput


def chunk(draft, offset, text, final=False):
    return dict(draft=draft, offset=offset, text=text, final=final)


def rejects(call):
    try:
        call()
    except (ValueError, OSError):
        return
    raise AssertionError('Unexpected draft write')


parts = []
stream = DraftInput()
stream.apply(chunk(1, 0, '甲😀\r\n'), parts.append, 42)
stream.apply(chunk(1, 5, '乙', True), parts.append, 42)
assert parts == ['甲😀\r\n', '乙']
rejects(lambda: stream.apply(chunk(1, 5, '重放'), parts.append, 42))
stream.apply(chunk(2, 0, 'A'), parts.append, 42)
rejects(lambda: stream.apply(chunk(2, 1, 'B'), parts.append, 43))
rejects(lambda: stream.apply(chunk(2, 1, 'C'), parts.append, 42))


def failed(_):
    raise OSError('Windows did not accept the batch')


rejects(lambda: stream.apply(chunk(3, 0, '失败'), failed, 42))
rejects(lambda: stream.apply(chunk(3, 2, '必须丢弃', True), parts.append, 42))
rejects(lambda: stream.apply(chunk(4, 0, '😀'*257, True), parts.append, 42))
stream.apply(chunk(5, 0, '完成', True), parts.append, 42)
assert parts == ['甲😀\r\n', '乙', 'A', '完成']
print('UTF-16 offsets, failed chunks, duplicate rejection and change of focus verified.')
