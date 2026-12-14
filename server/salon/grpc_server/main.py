import os
from concurrent import futures
from pathlib import Path

import grpc
from salon_proto import game_pb2_grpc as rpc
from salon.grpc_server.servicer import Game

def create_server(address, game=None):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    rpc.add_GameServicer_to_server(game if game is not None else Game(), server)
    port = server.add_insecure_port(address)
    return server, port


def create_game() -> Game:
    """Create the game session, logging battles to the SALON_LOG_DIR folder when it is set."""
    log_dir = os.environ.get("SALON_LOG_DIR")
    if not log_dir:
        return Game()
    return Game(log_dir=Path(log_dir))


def main():
    address = os.environ.get("SALON_ADDRESS", "127.0.0.1:50051")# if defined will use SALON_ADDRESS
    server, port = create_server(address, create_game())
    server.start()
    print(f"server running on {address} (Ctrl+C to stop)")
    server.wait_for_termination()

if __name__ == "__main__":
    main()

#this command to run server(from \server): python -m salon.grpc_server.main