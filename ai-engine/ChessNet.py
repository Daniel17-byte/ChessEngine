import torch
import torch.nn as nn
import torch.nn.functional as F


class SEBlock(nn.Module):
    """Squeeze-and-Excitation block pentru viziune globală pe toată tabla 8x8."""
    def __init__(self, channels, reduction=8):
        super().__init__()
        self.fc1 = nn.Linear(channels, channels // reduction)
        self.fc2 = nn.Linear(channels // reduction, channels)

    def forward(self, x):
        b, c, _, _ = x.size()
        y = x.mean(dim=(2, 3))
        y = F.relu(self.fc1(y))
        y = torch.sigmoid(self.fc2(y)).view(b, c, 1, 1)
        return x * y


class ResidualBlock(nn.Module):
    """Residual block: conv → BN → ReLU → conv → BN → (optional SE) + skip"""
    def __init__(self, channels, use_se=True):
        super().__init__()
        self.conv1 = nn.Conv2d(channels, channels, kernel_size=3, padding=1)
        self.bn1 = nn.BatchNorm2d(channels)
        self.conv2 = nn.Conv2d(channels, channels, kernel_size=3, padding=1)
        self.bn2 = nn.BatchNorm2d(channels)
        self.se = SEBlock(channels) if use_se else None

    def forward(self, x):
        residual = x
        out = F.relu(self.bn1(self.conv1(x)))
        out = self.bn2(self.conv2(out))
        if self.se is not None:
            out = self.se(out)
        out = out + residual
        return F.relu(out)


class ChessNet(nn.Module):
    """
    DaniBot / Norisor v2 network — AlphaZero-style policy + value heads.

    Input:  [B, 18, 8, 8]
    Output: policy logits [B, n_moves],  value [-1..+1] [B, 1]
    """
    def __init__(self, n_moves, in_channels=18, n_filters=128, n_res_blocks=8, use_se=True):
        super().__init__()
        self.n_moves = n_moves

        # Initial conv to expand channels
        self.conv_in = nn.Conv2d(in_channels, n_filters, kernel_size=3, padding=1)
        self.bn_in = nn.BatchNorm2d(n_filters)

        # Residual tower
        self.res_blocks = nn.Sequential(
            *[ResidualBlock(n_filters, use_se=use_se) for _ in range(n_res_blocks)]
        )

        # Policy head
        self.policy_conv = nn.Conv2d(n_filters, 32, kernel_size=1)
        self.policy_bn = nn.BatchNorm2d(32)
        self.policy_fc = nn.Linear(32 * 8 * 8, n_moves)

        # Value head
        self.value_conv = nn.Conv2d(n_filters, 1, kernel_size=1)
        self.value_bn = nn.BatchNorm2d(1)
        self.value_fc1 = nn.Linear(8 * 8, 256)
        self.value_fc2 = nn.Linear(256, 1)

    def forward(self, x):
        # x: [B, 18, 8, 8]
        x = F.relu(self.bn_in(self.conv_in(x)))
        x = self.res_blocks(x)

        # Policy head
        p = F.relu(self.policy_bn(self.policy_conv(x)))
        p = p.view(p.size(0), -1)
        p = self.policy_fc(p)

        # Value head
        v = F.relu(self.value_bn(self.value_conv(x)))
        v = v.view(v.size(0), -1)
        v = F.relu(self.value_fc1(v))
        v = torch.tanh(self.value_fc2(v))

        return p, v


def load_chessnet_auto(path, n_moves, device):
    """Încarcă automat atât modele vechi (4 blocuri fără SE), cât și Norisor v2 (8 blocuri + SE)."""
    state = torch.load(path, map_location=device, weights_only=True)
    block_indices = [
        int(k.split(".")[1])
        for k in state.keys()
        if k.startswith("res_blocks.") and len(k.split(".")) > 2 and k.split(".")[1].isdigit()
    ]
    n_blocks = (max(block_indices) + 1) if block_indices else 4
    has_se = any(".se." in k for k in state.keys())
    model = ChessNet(n_moves, n_res_blocks=n_blocks, use_se=has_se).to(device)
    model.load_state_dict(state)
    return model
