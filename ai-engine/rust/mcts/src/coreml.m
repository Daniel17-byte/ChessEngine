#import <CoreML/CoreML.h>
#import <Foundation/Foundation.h>

// All predictions on a session are serialized by the Rust model mutex.
// Retain at most two input shapes, including their feature providers.
@interface ChessMLSession : NSObject
@property(nonatomic, strong) MLModel *model;
@property(nonatomic, strong) MLMultiArray *board;
@property(nonatomic, strong) MLDictionaryFeatureProvider *features;
@property(nonatomic, strong) MLMultiArray *previousBoard;
@property(nonatomic, strong) MLDictionaryFeatureProvider *previousFeatures;
@end
@implementation ChessMLSession
@end

static void failure(char *error, NSString *message) {
    snprintf(error, 1024, "%s", message.UTF8String ?: "CoreML failure");
}

void *chess_ml_load(const char *path, char *error) {
    @autoreleasepool {
        @try {
            NSError *err = nil;
            NSURL *url = [NSURL fileURLWithPath:[NSString stringWithUTF8String:path]];
            NSURL *compiled = [MLModel compileModelAtURL:url error:&err];
            if (!compiled) {
                failure(error, err.localizedDescription);
                return NULL;
            }
            MLModelConfiguration *config = [MLModelConfiguration new];
            config.computeUnits = MLComputeUnitsAll;
            MLModel *model = [MLModel modelWithContentsOfURL:compiled configuration:config error:&err];
            [[NSFileManager defaultManager] removeItemAtURL:compiled error:NULL];
            if (!model) {
                failure(error, err.localizedDescription);
                return NULL;
            }
            ChessMLSession *session = [ChessMLSession new];
            session.model = model;
            return (__bridge_retained void *)session;
        } @catch (NSException *ex) {
            failure(error, ex.reason);
            return NULL;
        }
    }
}

void chess_ml_release(void *handle) {
    @autoreleasepool { (void)CFBridgingRelease(handle); }
}

static BOOL copyHead(MLMultiArray *a, NSUInteger rows, NSUInteger cols, float *out) {
    if (a.shape.count != 2 || a.shape[0].unsignedIntegerValue != rows ||
        a.shape[1].unsignedIntegerValue != cols) return NO;
    if (a.dataType == MLMultiArrayDataTypeFloat32 &&
        a.strides[1].integerValue == 1 && (rows == 1 || a.strides[0].unsignedIntegerValue == cols)) {
        memcpy(out, a.dataPointer, rows * cols * sizeof(float));
    } else {
        for (NSUInteger i = 0; i < rows; ++i)
            for (NSUInteger j = 0; j < cols; ++j)
                out[i*cols+j] = [a objectForKeyedSubscript:@[@(i), @(j)]].floatValue;
    }
    return YES;
}

int chess_ml_run(void *handle, const uint8_t *input, size_t rows, size_t moves,
                 float *policy, float *value, char *error) {
    @autoreleasepool {
        @try {
            NSError *err = nil;
            ChessMLSession *session = (__bridge ChessMLSession *)handle;
            if (session.board.count != rows * 1152) {
                MLMultiArray *board = session.previousBoard;
                MLDictionaryFeatureProvider *features = session.previousFeatures;
                if (board.count != rows * 1152) {
                    board = [[MLMultiArray alloc] initWithShape:@[@(rows), @18, @8, @8]
                        dataType:MLMultiArrayDataTypeFloat32 error:&err];
                    features = board ? [[MLDictionaryFeatureProvider alloc]
                        initWithDictionary:@{@"board":board} error:&err] : nil;
                    if (!features) {
                        failure(error, err.localizedDescription);
                        return 0;
                    }
                }
                session.previousBoard = session.board;
                session.previousFeatures = session.features;
                session.board = board;
                session.features = features;
            }
            memcpy(session.board.dataPointer, input, rows * 1152 * sizeof(float));
            id<MLFeatureProvider> result = [session.model predictionFromFeatures:session.features error:&err];
            if (!result || !copyHead([result featureValueForName:@"policy"].multiArrayValue, rows, moves, policy)
                || !copyHead([result featureValueForName:@"value"].multiArrayValue, rows, 1, value)) {
                failure(error, err.localizedDescription ?: @"Unexpected CoreML output shape");
                return 0;
            }
            return 1;
        } @catch (NSException *ex) {
            failure(error, ex.reason);
            return 0;
        }
    }
}
