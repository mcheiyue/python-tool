import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
from PIL import Image
from core.utils.resource_path import get_resource_path

# Constants
ALPHA_THRESHOLD = 0.002  # Ignore very small alpha values (noise)
MAX_ALPHA = 0.99         # Avoid division by near-zero values
LOGO_VALUE = 255.0       # Color value for white watermark

class GeminiWatermarkRemover:
    def __init__(self):
        self.bg48_path = get_resource_path("assets/watermark/bg_48.png")
        self.bg96_path = get_resource_path("assets/watermark/bg_96.png")
        self.alpha_maps = {}  # Cache alpha maps
        self._alpha_lock = threading.Lock()
        
    def _load_bg_image(self, size: int) -> Image.Image:
        """Load background image for specific size"""
        path = self.bg48_path if size == 48 else self.bg96_path
        if not os.path.exists(path):
            raise FileNotFoundError(f"Watermark background resource not found: {path}")
        return Image.open(path).convert('RGB')
        
    def detect_watermark_config(self, width: int, height: int) -> dict:
        """Detect watermark configuration based on image size"""
        # Gemini's watermark rules:
        # If both image width and height are greater than 1024, use 96×96 watermark
        # Otherwise, use 48×48 watermark
        if width > 1024 and height > 1024:
            return {
                "logoSize": 96,
                "marginRight": 64,
                "marginBottom": 64
            }
        else:
            return {
                "logoSize": 48,
                "marginRight": 32,
                "marginBottom": 32
            }
            
    def calculate_alpha_map(self, bg_image: Image.Image) -> np.ndarray:
        """Calculate alpha map from background image"""
        # Convert to numpy array
        img_array = np.array(bg_image, dtype=np.float32)
        
        # Calculate max channel value and normalize to [0, 1]
        # alphaMap[i] = max(r, g, b) / 255.0
        alpha_map = np.max(img_array, axis=2) / 255.0
        
        return alpha_map
        
    def get_alpha_map(self, size: int) -> np.ndarray:
        """Get or calculate alpha map for specific size"""
        with self._alpha_lock:
            if size in self.alpha_maps:
                return self.alpha_maps[size]

            bg_image = self._load_bg_image(size)
            alpha_map = self.calculate_alpha_map(bg_image)
            self.alpha_maps[size] = alpha_map
            return alpha_map
        
    def calculate_watermark_position(self, width: int, height: int, config: dict) -> dict:
        """Calculate watermark position"""
        logo_size = config["logoSize"]
        margin_right = config["marginRight"]
        margin_bottom = config["marginBottom"]
        
        return {
            "x": width - margin_right - logo_size,
            "y": height - margin_bottom - logo_size,
            "width": logo_size,
            "height": logo_size
        }
        
    def _has_transparency(self, image: Image.Image) -> bool:
        """Check whether an image carries transparency data"""
        bands = image.getbands()
        return "A" in bands or "a" in bands or "transparency" in image.info

    def remove_watermark(self, image_data: np.ndarray, alpha_map: np.ndarray, position: dict) -> np.ndarray:
        """Remove watermark using reverse alpha blending"""
        x = position["x"]
        y = position["y"]
        w = position["width"]
        h = position["height"]

        if w <= 0 or h <= 0:
            return image_data

        # Extract watermark region
        region = image_data[y:y+h, x:x+w].astype(np.float32)

        # Prepare alpha map (broadcast across RGB channels)
        # alpha_map shape: (h, w), region shape: (h, w, 3) or (h, w, 4)
        mask_threshold = (alpha_map >= ALPHA_THRESHOLD)[:, :, np.newaxis]

        # Limit alpha value to avoid division by near-zero
        alpha = np.minimum(alpha_map, MAX_ALPHA)[:, :, np.newaxis]
        one_minus_alpha = 1.0 - alpha

        # Vectorized reverse alpha blending across RGB channels only:
        # original = (watermarked - alpha * logo) / (1 - alpha)
        rgb = region[:, :, :3]
        original = (rgb - alpha * LOGO_VALUE) / one_minus_alpha
        region[:, :, :3] = np.where(
            mask_threshold,
            np.clip(original, 0, 255),  # Clip to valid range
            rgb,
        )

        # Update original image data
        image_data[y:y+h, x:x+w] = region.astype(np.uint8)

        return image_data

    def process_image_data(self, image: Image.Image) -> Image.Image:
        """Process PIL Image object and return a new Image object (for preview)"""
        if image.mode in ("RGB", "RGBA"):
            result = image.copy()
        else:
            target_mode = "RGBA" if self._has_transparency(image) else "RGB"
            result = image.convert(target_mode)

        width, height = result.size

        # Detect config
        config = self.detect_watermark_config(width, height)
        position = self.calculate_watermark_position(width, height, config)

        x = position["x"]
        y = position["y"]
        w = position["width"]
        h = position["height"]

        # Clamp watermark box to image bounds to safely handle small images
        x1 = max(0, x)
        y1 = max(0, y)
        x2 = min(width, x + w)
        y2 = min(height, y + h)
        if x1 >= x2 or y1 >= y2:
            return result

        # Get alpha map and slice to the clamped region
        alpha_map = self.get_alpha_map(config["logoSize"])
        alpha_slice = alpha_map[y1 - y:y2 - y, x1 - x:x2 - x]

        # Crop only the watermark patch, process in NumPy, and paste back
        patch = result.crop((x1, y1, x2, y2))
        patch_data = np.array(patch)
        processed_patch = self.remove_watermark(
            patch_data,
            alpha_slice,
            {"x": 0, "y": 0, "width": x2 - x1, "height": y2 - y1},
        )
        result.paste(Image.fromarray(processed_patch), (x1, y1))

        return result

    def process_image(self, input_path: str, output_path: str = None, *, on_log=None, on_finished=None) -> bool:
        """处理图片文件"""
        try:
            if on_log:
                on_log(f"Processing: {os.path.basename(input_path)}")
            
            with Image.open(input_path) as img:
                processed_img = self.process_image_data(img)
                
                # Determine output path
                if not output_path:
                    output_path = self.default_output_path(input_path)
                
                # Create output directory if needed
                os.makedirs(os.path.dirname(output_path), exist_ok=True)
                
                # Save result
                # Preserve format specific options if possible, but default to simple save
                save_kwargs = {}
                if img.format == 'JPEG':
                    save_kwargs['quality'] = 95
                    save_kwargs['subsampling'] = 0
                
                # Convert back to original mode only when processing changed it
                if processed_img.mode != img.mode:
                    processed_img = processed_img.convert(img.mode)
                        
                processed_img.save(output_path, format=img.format, **save_kwargs)
                
            if on_log:
                on_log(f"Successfully processed: {os.path.basename(output_path)}")
            if on_finished:
                on_finished(True, output_path)
            return True
            
        except Exception as e:
            error_msg = f"Failed to process {os.path.basename(input_path)}: {str(e)}"
            if on_log:
                on_log(error_msg)
            if on_finished:
                on_finished(False, error_msg)
            return False

    def default_output_path(self, input_path: str) -> str:
        """单文件模式与批处理共用的默认输出名：<原文件名>_clean<扩展名>"""
        dir_name = os.path.dirname(input_path)
        name, ext = os.path.splitext(os.path.basename(input_path))
        return os.path.join(dir_name, f"{name}_clean{ext}")

    def batch_output_path(self, source: str, output_dir: str) -> str:
        """批处理把结果集中到 output_dir，只改目录不改命名约定"""
        return os.path.join(output_dir, os.path.basename(self.default_output_path(source)))

    def process_batch(
        self,
        files,
        output_dir=None,
        *,
        on_log=None,
        on_progress=None,
        max_workers=None,
        should_cancel=None,
    ) -> list:
        """批量去水印，返回成功产出的路径（保持输入顺序）；单个失败不影响其余文件"""
        file_list = list(files)
        total = len(file_list)
        if total == 0:
            return []

        is_cancelled = should_cancel if should_cancel is not None else (lambda: False)
        if is_cancelled():
            return []

        resolved_items: list[tuple[int, str, str]] = []
        grouped_items: dict[str, list[tuple[int, str, str]]] = {}
        for index, path in enumerate(file_list):
            target = (
                self.batch_output_path(path, output_dir)
                if output_dir
                else self.default_output_path(path)
            )
            item = (index, path, target)
            resolved_items.append(item)
            key = os.path.normcase(os.path.normpath(target))
            grouped_items.setdefault(key, []).append(item)

        groups = list(grouped_items.values())
        num_groups = len(groups)

        if max_workers is None:
            workers = min(4, os.cpu_count() or 1, num_groups)
        else:
            workers = min(max(1, int(max_workers)), num_groups)

        if num_groups <= 1 or workers <= 1:
            results = []
            for index, path, target in resolved_items:
                if is_cancelled():
                    break
                if on_progress:
                    on_progress(index + 1, total, os.path.basename(path))
                ok = self.process_image(path, target, on_log=on_log)
                if ok:
                    results.append(target)
            return results

        if on_log is not None:
            log_lock = threading.Lock()

            def safe_log(message):
                with log_lock:
                    on_log(message)
        else:
            safe_log = None

        def _run_group(items: list[tuple[int, str, str]]):
            group_results: list[tuple[int, str, str | None]] = []
            for index, path, target in items:
                if is_cancelled():
                    break
                try:
                    ok = self.process_image(path, target, on_log=safe_log)
                except Exception:
                    ok = False
                group_results.append((index, path, target if ok else None))
            return group_results

        ordered_outputs: list[str | None] = [None] * total
        completed = 0

        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_group = {}
            for group in groups:
                if is_cancelled():
                    break
                future = executor.submit(_run_group, group)
                future_to_group[future] = group

            if is_cancelled():
                for pending in future_to_group:
                    pending.cancel()

            for future in as_completed(future_to_group):
                if future.cancelled():
                    continue
                try:
                    group_results = future.result()
                except Exception:
                    group_results = []
                for index, path, output_path in group_results:
                    if output_path is not None:
                        ordered_outputs[index] = output_path
                    completed += 1
                    if on_progress:
                        on_progress(completed, total, os.path.basename(path))
                if is_cancelled():
                    for pending in future_to_group:
                        pending.cancel()

        return [path for path in ordered_outputs if path is not None]