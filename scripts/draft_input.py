"""Keep pipelined text in order and fence its remaining chunks after an error."""

MAX_DRAFT_UNITS = 4096
MAX_CHUNK_UNITS = 512


class DraftInput:
    def __init__(self):
        self.identifier = 0
        self.offset = 0
        self.open = False
        self.target = None

    def apply(self, event, insert, target):
        identifier = event.get('draft')
        offset = event.get('offset')
        final = event.get('final')
        if type(identifier) is not int or not 0 < identifier <= 2**53 - 1:
            raise ValueError('无效的文字发送编号')
        if identifier < self.identifier or (identifier > self.identifier and offset != 0):
            raise ValueError('此段文字的发送已结束')
        if identifier > self.identifier:
            self.identifier = identifier
            self.target = target
            self.offset = 0
            self.open = True
        if not self.open:
            raise ValueError('此前的文字发送已中断')
        # Any exception leaves this draft closed, including a partially
        # accepted Windows batch. Subsequent chunks cannot skip ahead.
        self.open = False
        if type(offset) is not int or offset != self.offset or type(final) is not bool:
            raise ValueError('文字发送顺序有误')
        if self.target != target:
            raise ValueError('Windows 输入焦点已改变')
        value = event.get('text')
        if not isinstance(value, str) or not value:
            raise ValueError('无效的文字分段')
        units = len(value.encode('utf-16-le')) // 2
        if units > MAX_CHUNK_UNITS or offset + units > MAX_DRAFT_UNITS:
            raise ValueError('文字分段超过长度限制')
        insert(value)
        self.offset += units
        self.open = not final
