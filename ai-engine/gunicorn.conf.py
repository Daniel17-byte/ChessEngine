"""Single API worker: sessions, game boards and Elo controls are process-local."""
workers = 1
worker_class = 'gthread'
threads = 32
preload_app = False  # Load PyTorch inside the worker, not before a fork.
timeout = 120
graceful_timeout = 15
accesslog = '-'
errorlog = '-'
capture_output = True
control_socket_disable = True  # No machine-global management socket is needed.
