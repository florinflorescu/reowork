from uvicorn.protocols.http.h11_impl import H11Protocol


class ClosingSafeH11Protocol(H11Protocol):
    def data_received(self, data: bytes) -> None:
        # Windows can deliver an already-queued read after transport.close().
        if self.transport.is_closing():
            return
        super().data_received(data)
